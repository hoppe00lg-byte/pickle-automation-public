#!/usr/bin/env python3
"""📡 블로그 키워드·이슈 레이더

공개 소스만으로 '지금 블로그에 쓸 만한 주제'를 뽑아
`work/trend-radar/output/radar-blog.md`(사람용)와 `radar-blog.json`(자동화용)을 만든다.

수집 소스
  1) 구글 트렌드 대한민국 급상승 RSS          (실시간 급상승 검색어)
  2) 구글 트렌드 미국 RSS                    (영문 블로그용)
  3) 구글 뉴스 분야별 검색 RSS (최근 7일)     (분야별 보도 흐름)
  4) 네이버 자동완성 API                     (메인 1 + 틈새 2 묶음 키워드)
  5) 네이버 크리에이터 어드바이저            (로그인 쿠키가 있을 때만, 없으면 건너뜀)

중복 제거
  `✍️-블록브리핑-블로그-자동-발행/notes.md`,
  `📝-구글-블로그-6개-애드센스-글-발행/notes.md` 의 최근 발행 제목과 비교해 이미 쓴 주제는 제외.

사용법
  python3 work/trend-radar/blog_radar.py            # 전체 실행
  python3 work/trend-radar/blog_radar.py --quiet    # 요약만 출력
"""
from __future__ import annotations

import argparse
import json
import math
import os
import re
import sys
import time
import xml.etree.ElementTree as ET
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import radar_lib as R                                    # noqa: E402

HT = "{https://trends.google.com/trending/rss}"

TRENDS_KR = "https://trends.google.com/trending/rss?geo=KR"
TRENDS_US = "https://trends.google.com/trending/rss?geo=US"
NEWS_SEARCH = "https://news.google.com/rss/search"
NAVER_AC = "https://ac.search.naver.com/nx/ac"
CREATOR_ADVISOR = "https://creator-advisor.naver.com"

# ---------------------------------------------------------------- 분야 정의
CATEGORIES = {
    "블록브리핑(코인·거시)": {
        "emoji": "🪙",
        "targets": "네이버 블로그 블록브리핑(코인뉴스·코인시황·금융및주식재테크) / "
                   "쫑이 아빠 가상자산(jjongpapa) / Easy Coin Walk(easycoinwalk, 영문)",
        "queries": ["비트코인 시세 전망 when:7d", "미국 금리 연준 증시 when:7d"],
        "seeds": ["비트코인", "코스피", "미국 금리", "환율"],
        "keywords": {
            "비트코인": 3, "이더리움": 2.5, "가상자산": 3, "암호화폐": 3, "코인": 1.5,
            "스테이블코인": 2.5, "알트코인": 2, "리플": 2, "솔라나": 2, "도지코인": 1,
            "비트코인ETF": 2.5, "ETF": 1.5, "반감기": 2, "업비트": 2, "빗썸": 2,
            "김치프리미엄": 2, "거래소": 1, "청산": 1.5, "온체인": 2, "고래": 1,
            "디지털자산기본법": 2.5, "코스피": 2, "코스닥": 1.5, "나스닥": 2,
            "S&P": 1.5, "연준": 3, "FOMC": 3, "금리": 2, "환율": 2, "달러": 1,
            "금값": 2, "유가": 1, "채권": 1, "인플레이션": 2, "마이크로스트래티지": 2,
            "MSTR": 2, "SEC": 2, "해시레이트": 1, "채굴": 1.5, "스왑": 1,
            "트럼프": 1.5, "엔비디아": 2, "앤트로픽": 1.5, "AI": 0.5,
        },
    },
    "코인·생활재테크": {
        "emoji": "💰",
        "targets": "쉬운 경제, 쉬운 재테크(easymoneyeasyfund) / 쫑이 아빠 가상자산(jjongpapa) 재테크 편",
        "queries": ["국민연금 연말정산 when:7d", "청약 적금 대출 금리 when:7d",
                    "정부지원금 환급금 신청 when:7d"],
        "seeds": ["국민연금", "연말정산", "주택청약", "정부지원금", "실업급여"],
        "keywords": {
            "재테크": 3, "연금": 3, "국민연금": 3, "퇴직연금": 2.5, "IRP": 2.5,
            "ISA": 2, "청약": 2.5, "주택청약": 2.5, "대출": 2, "금리인하": 2,
            "예금": 2, "적금": 2, "배당": 2, "세금": 2, "연말정산": 3,
            "종합소득세": 2, "건강보험료": 2.5, "4대보험": 2.5, "기초연금": 2.5,
            "노후": 3, "은퇴": 2.5, "지원금": 2.5, "환급": 2.5, "보험": 2,
            "상속": 1, "증여": 1.5, "월세": 1, "전세": 1, "재개발": 1,
            "실업급여": 2.5, "근로장려금": 2.5, "청년도약": 1.5, "주식": 1,
            "배당주": 2, "물가": 1.5, "생활비": 1.5, "카드": 1, "포인트": 0.5,
        },
    },
    "건강": {
        "emoji": "💪",
        "targets": "쫑이아빠 건강(jjongfather1)",
        "queries": ["중년 건강 관리 when:7d", "혈당 혈압 콜레스테롤 when:7d",
                    "근감소증 근력 운동 when:7d"],
        "seeds": ["혈당 관리", "중년 건강", "근력운동", "영양제"],
        "keywords": {
            "건강": 2, "혈압": 3, "혈당": 3, "당뇨": 3, "콜레스테롤": 2.5,
            "중성지방": 2, "근감소": 3, "근력": 2, "단백질": 2, "비타민": 2,
            "영양제": 1.5, "수면": 2, "불면": 2, "관절": 2, "무릎": 2,
            "허리": 1, "디스크": 1, "오십견": 1, "갱년기": 3, "전립선": 2.5,
            "치매": 3, "뇌졸중": 2, "심장": 2, "암": 2, "독감": 2,
            "예방접종": 2, "면역": 1, "유산균": 1, "체중": 2, "다이어트": 1,
            "걷기": 1, "스트레칭": 1, "백내장": 1, "잇몸": 1, "간": 1,
            "신장": 1, "갑상선": 2, "통풍": 1, "골다공증": 2, "식단": 1.5,
            "운동": 1.5, "노화": 1.5, "치매예방": 2.5, "수면시간": 1.5,
        },
    },
    "여행": {
        "emoji": "✈️",
        "targets": "쫑이아빠 여행(jjongfather)",
        "queries": ["해외여행 항공권 when:7d", "유럽여행 환전 준비물 when:7d",
                    "이탈리아 그리스 여행 when:7d"],
        "seeds": ["해외여행", "항공권", "유럽여행", "환전"],
        "keywords": {
            "여행": 2, "해외여행": 2.5, "항공": 2, "항공권": 2.5, "비행기": 1,
            "호텔": 2, "숙소": 2, "리조트": 1, "유럽": 2.5, "일본": 1.5,
            "중국": 1, "베트남": 2, "태국": 2, "필리핀": 1, "대만": 1.5,
            "괌": 1, "사이판": 1, "하와이": 1.5, "이탈리아": 2.5, "그리스": 2.5,
            "터키": 2.5, "스페인": 1.5, "프랑스": 1.5, "크로아티아": 1.5,
            "환전": 2.5, "유심": 2, "eSIM": 2, "로밍": 1, "비자": 2,
            "패키지": 2, "자유여행": 1.5, "크루즈": 2, "제주": 1, "부산": 1,
            "루브르": 1, "바티칸": 1, "산토리니": 1.5, "카파도키아": 2,
            "두바이": 1, "경유": 1.5, "마일리지": 2, "여행경비": 2, "배낭": 1,
            "공항": 1.5, "수하물": 1.5,
        },
    },
    "글로벌·문화(영문)": {
        "emoji": "🌍",
        "targets": "Beats & Streets Korea(beatsandstreetskorea, 영문) / "
                   "Easy Coin Walk(easycoinwalk, 영문)",
        "queries": ["Korea culture foreigners", "Korean travel Seoul",
                    "Bitcoin crypto market"],
        "seeds": ["Korea travel", "Korean culture", "bitcoin"],
        "keywords": {
            "korea": 2, "seoul": 2, "korean": 2, "bitcoin": 2.5, "crypto": 3,
            "culture": 1, "food": 1, "travel": 1, "expat": 1, "suneung": 2.5,
            "hallyu": 2, "k-pop": 2, "kdrama": 2, "ai": 1.5, "nvidia": 2,
            "federal reserve": 3, "inflation": 2, "stock market": 2,
            "earnings": 1, "won": 1.5, "jeju": 1.5, "busan": 1.5,
            "chuseok": 1.5, "hagwon": 1.5, "military service": 1.5,
        },
        "english": True,
    },
}

# 통합 추천에서 분야별 최대 노출 수
TOP_PER_CATEGORY = 5
TOP_OVERALL = 5


# ---------------------------------------------------------------- 유틸
def fetch_xml(sess, url: str, params: dict | None = None):
    r = R.http_get(sess, url, params=params)
    if r is None:
        return None
    try:
        root = ET.fromstring(r.content)
    except ET.ParseError as exc:
        print(f"  [warn] RSS 파싱 실패 {url[:70]} {exc}")
        return None
    return root


def trends_items(root) -> list[dict]:
    out = []
    for item in root.findall(".//item"):
        title = (item.findtext("title") or "").strip()
        if not title:
            continue
        pub = R.parse_rss_date(item.findtext("pubDate"))
        news = []
        for ni in item.findall(f"{HT}news_item"):
            news.append({
                "title": R.strip_html(ni.findtext(f"{HT}news_item_title") or ""),
                "url": (ni.findtext(f"{HT}news_item_url") or "").strip(),
                "source": (ni.findtext(f"{HT}news_item_source") or "").strip(),
            })
        out.append({
            "keyword": title,
            "traffic": R.parse_count(item.findtext(f"{HT}approx_traffic")),
            "published": pub,
            "news": [n for n in news if n["title"]],
            "picture": (item.findtext(f"{HT}picture") or "").strip(),
        })
    return out


def news_items(root) -> list[dict]:
    out = []
    for item in root.findall(".//item"):
        raw_title = R.strip_html(item.findtext("title") or "")
        if not raw_title:
            continue
        source = R.strip_html(item.findtext("source") or "")
        title = raw_title
        if source and title.endswith(f"- {source}"):
            title = title[: -len(source) - 2].strip()
        elif " - " in title:
            head, _, tail = title.rpartition(" - ")
            if 0 < len(tail) <= 20:
                title = head.strip()
                source = source or tail
        out.append({
            "title": title,
            "url": (item.findtext("link") or "").strip(),
            "source": source,
            "published": R.parse_rss_date(item.findtext("pubDate")),
            "cluster": None,
        })
    return out


class Autocomplete:
    """네이버 자동완성(연관검색어) 조회 + 메모리/디스크 캐시."""

    def __init__(self, sess, ttl_hours: float = 12):
        self.sess = sess
        self.ttl = ttl_hours * 3600
        self.cache = R.load_cache("naver_autocomplete.json")
        self.calls = 0
        self.errors = 0

    def get(self, query: str) -> list[str]:
        key = query.strip()
        if not key:
            return []
        hit = self.cache.get(key)
        if hit and time.time() - hit.get("t", 0) < self.ttl:
            return hit.get("v", [])
        params = {"q": key, "con": "1", "frm": "nv", "ans": "2",
                  "r_format": "json", "r_enc": "UTF-8", "r_unicode": "0",
                  "t_koreng": "1", "run": "2", "rev": "4",
                  "q_enc": "UTF-8", "st": "100"}
        r = R.http_get(self.sess, NAVER_AC, params=params, retries=1)
        self.calls += 1
        values: list[str] = []
        if r is not None:
            try:
                data = r.json()
                for group in data.get("items") or []:
                    for entry in group:
                        if isinstance(entry, list) and entry:
                            kw = str(entry[0]).strip()
                            if kw and kw != key:
                                values.append(kw)
            except Exception:                                    # noqa: BLE001
                self.errors += 1
        else:
            self.errors += 1
        self.cache[key] = {"t": time.time(), "v": values}
        R.polite_sleep(0.25, 0.5)
        return values

    def save(self) -> None:
        R.save_cache("naver_autocomplete.json", self.cache)


def creator_advisor(sess, log: R.SourceLog) -> None:
    """로그인 쿠키가 준비된 경우에만 보조 수집. 없으면 조용히 건너뛴다."""
    cookie = os.environ.get("NAVER_CA_COOKIE", "").strip()
    cookie_file = R.RADAR_DIR / "secrets" / "naver_cookies.txt"
    if not cookie and cookie_file.exists():
        cookie = cookie_file.read_text(encoding="utf-8").strip()
    if not cookie:
        log.add("네이버 크리에이터 어드바이저", True, "로그인 쿠키 없음 → 미사용(공개 소스로 대체)", 0)
        return
    s = R.session()
    s.headers["Cookie"] = cookie
    start = time.time()
    r = R.http_get(s, "https://creator-advisor.naver.com/api/v1/keyword/trend",
                   retries=0)
    ok = bool(r and "json" in r.headers.get("content-type", ""))
    log.add("네이버 크리에이터 어드바이저", ok,
            "로그인 세션 사용" if ok else "응답이 HTML(로그인 만료) → 미사용",
            0, time.time() - start)


def kw_in(kw: str, norm: str) -> bool:
    """키워드가 본문에 들어있는지. 영문/숫자는 단어 경계로, 한글은 띄어쓰기 무시로 본다."""
    k = R.norm_text(kw).strip()
    if not k:
        return False
    if re.fullmatch(r"[0-9a-z&+ ]+", k):
        body = re.escape(k).replace(r"\ ", r"\s+")
        return re.search(rf"(?<![0-9a-z&]){body}(?![0-9a-z&])", norm) is not None
    return k.replace(" ", "") in norm.replace(" ", "")


def match_keywords(text: str, kw_map: dict[str, float]) -> list[tuple[str, float]]:
    """분야 키워드 사전과 제목을 매칭(긴 키워드 우선, 중복 방지)."""
    norm = R.norm_text(text)
    hits: list[tuple[str, float]] = []
    used: list[str] = []
    for kw, weight in sorted(kw_map.items(), key=lambda kv: -len(kv[0])):
        k = R.norm_text(kw).replace(" ", "")
        if not k or k in used:
            continue
        if kw_in(kw, norm):
            if any(k in u for u in used):
                continue
            hits.append((kw, weight))
            used.append(k)
    return hits


# 너무 뻔해서 검색 키워드로 쓰기엎은 메인 후보 → 기사 제목에서 구체적 표현으로 승격
GENERIC_MAINS = {
    "ai", "코인", "금리", "주식", "달러", "etf", "여행", "건강", "운동", "보험",
    "카드", "세금", "물가", "암", "간", "눈", "장", "korea", "korean", "crypto",
    "culture", "travel", "food", "bitcoin", "주가", "시장", "경제", "정부", "신청",
}

# 자동완성에 붙는 잡음(연예인 동명이인·정의어·도메인) 차단
NICHE_BLOCK = re.compile(
    r"(나무위키|프로필|인스타|몸매|노래|가사|실물|나이|결혼|fap|야동|성인|도메인|"
    r"\.com|\.kr|\.net|tistory|티스토리|디시|웹툰|토렌트|주소|바로가기|홈페이지|앱 설치|"
    r"투바투|txt |bts|배우|드라마 출연|뜻$)", re.I)

INTENT_WORDS = ("증상", "방법", "낮추는", "높이는", "줄이는", "조건", "신청", "기간",
                "얼마", "비교", "준비물", "코스", "일정", "수수료", "전망", "시세",
                "계산", "조회", "순위", "후기", "추천", "이유", "원인", "치료", "음식",
                "효과", "부작용", "가격", "할인", "차이", "예약", "일지", "어디",
                "일까", "하는법", "사는법", "받는법", "자격", "대상", "마감")


STOP_TOKENS = {"the", "a", "an", "in", "on", "of", "to", "and", "for", "with", "at",
               "by", "from", "as", "is", "are", "was", "were", "be", "been", "this",
               "that", "it", "its", "his", "her", "their", "says", "said", "new",
               "after", "over", "into", "more", "than", "up", "out", "why", "how",
               "what", "who", "when", "where", "will", "can", "may", "amid", "via",
               "vs", "not", "but", "you", "your", "we", "our", "they", "he", "she"}


VERB_TAIL = {"fell", "rose", "grew", "lost", "won", "jumped", "tumbled",
             "falls", "fall", "falling", "rises", "rise", "rising", "surges",
             "surge", "surged", "drops", "drop", "dropped", "jumps", "jump", "says",
             "said", "wins", "won", "hits", "top", "tops", "gains", "gained",
             "slides", "slide", "soars", "soar", "plunges", "plunge", "climbs",
             "climb", "slips", "slip", "adds", "set", "sets", "plans", "warns",
             "faces", "eyes", "sees", "makes", "takes", "buy", "sell", "rally",
             "sinks", "sink", "slump", "slumps", "hit"}


NUMBER_WORDS = {"one", "two", "three", "four", "five", "six", "seven", "eight", "nine",
                "ten", "first", "second", "third", "year", "years", "day", "days",
                "week", "weeks", "month", "months", "today", "now", "2024", "2025", "2026"}


def clean_tokens(text: str) -> list[str]:
    return [t for t in R.norm_text(text).split()
            if len(t) > 1 and t not in STOP_TOKENS and not t.isdigit()]


BAD_TAIL = re.compile(
    r"(의|으로|로|에서|에게|부터|까지|보다는|보다|처럼|만큼|이라고|라고|이라는|이라|이며|"
    r"하며|했던|했다|한다|됩니다|입니다|이다|이고|인데|지만)$")


def looks_like_phrase(phrase: str) -> bool:
    """승격된 표현이 검색어로 쓸 만한 명사구인지 대충 판정(조사·서술어로 끝나면 탈락)."""
    toks = phrase.split()
    if len(toks) < 2:
        return False
    last = toks[-1]
    if len(last) < 2 or BAD_TAIL.search(last):
        return False
    if any(BAD_TAIL.search(t) for t in toks):
        return False
    if any(len(t) < 2 for t in toks):
        return False
    return True


def promote_phrase(main: str, titles: list[str]) -> str:
    """기사 클러스터 제목에서 메인 키워드와 함께 자주 붙어 나오는 2~3어절을 찾아 구체화."""
    if not titles:
        return main
    mt = set(R.norm_text(main).split())
    mcore = R.norm_text(main).replace(" ", "")
    grams: dict[str, int] = {}
    for title in titles:
        toks = clean_tokens(title)
        seen = set()
        for n in (2, 3):
            for i in range(len(toks) - n + 1):
                g = toks[i:i + n]
                if not any(g):
                    continue
                joined = "".join(g)
                if not (mt & set(g)) and mcore not in joined:
                    continue
                if mcore in joined and len(mcore) < 2:
                    continue
                seen.add(" ".join(g))
        for g in seen:
            grams[g] = grams.get(g, 0) + 1
    if not grams:
        return main
    best, best_score = None, 0.0
    for g, df in grams.items():
        if df < 2:
            continue
        word_count = len(g.split())
        if word_count < 2 or word_count > 4:
            continue
        if g.split()[-1] in VERB_TAIL or g.split()[-1] in NUMBER_WORDS:
            continue
        score = df * (1.0 if word_count == 2 else 0.8)
        if score > best_score:
            best, best_score = g, score
    if not best:
        return main
    if R.norm_text(best).replace(" ", "") == mcore:
        return main
    return best


def niche_from_headlines(main: str, titles: list[str], limit: int = 2) -> list[str]:
    """영문처럼 자동완성을 쓰기 어려운 경우 기사 제목의 반복 표현에서 틈새 키워드를 만든다."""
    mt = set(R.norm_text(main).split())
    grams: dict[str, int] = {}
    for title in titles:
        toks = clean_tokens(title)
        seen = set()
        for n in (2, 3):
            for i in range(len(toks) - n + 1):
                g = toks[i:i + n]
                if not (mt & set(g)):
                    continue
                if len(" ".join(g)) < 6:
                    continue
                seen.add(" ".join(g))
        for g in seen:
            grams[g] = grams.get(g, 0) + 1
    ranked = sorted(grams.items(), key=lambda kv: (-kv[1], -len(kv[0])))
    out: list[str] = []
    for g, df in ranked:
        if df < 2:
            continue
        if R.norm_text(g).replace(" ", "") == R.norm_text(main).replace(" ", ""):
            continue
        if g.split()[-1] in VERB_TAIL or g.split()[-1] in NUMBER_WORDS:
            continue
        if g.split()[0] in VERB_TAIL:
            continue
        if any(R.similarity(g, o) >= 0.5 for o in out):
            continue
        out.append(g)
        if len(out) >= limit:
            break
    return out


def cluster_news(items: list[dict], threshold: float = 0.3) -> list[list[dict]]:
    clusters: list[list[dict]] = []
    for it in items:
        placed = False
        for cl in clusters:
            if R.similarity(it["title"], cl[0]["title"]) >= threshold:
                cl.append(it)
                placed = True
                break
        if not placed:
            clusters.append([it])
    return clusters


def recency_score(dt: datetime | None, now: datetime) -> float:
    if not dt:
        return 0.4
    hours = max((now - dt).total_seconds() / 3600, 0)
    if hours <= 6:
        return 1.0
    if hours <= 24:
        return 0.9
    if hours <= 72:
        return 0.7
    if hours <= 168:
        return 0.5
    return 0.3


def pick_niche(main: str, ac: "Autocomplete", published: list[dict],
               cat: str, used_elsewhere: set[str],
               headlines: list[dict] | None = None) -> tuple[list[str], str]:
    """메인 키워드에 붙일 틈새 키워드 2개를 고른다.

    자동완성에는 연예인 동명이인·정의어·도메인 같은 잡음이 많아
    '메인 포함 + (분야 키워드 또는 의도어) + 길이/형태' 조건을 통과한 것만 쓴다.
    """
    cfg = CATEGORIES[cat]
    cat_kw = cfg["keywords"]
    titles = [h["title"] for h in (headlines or [])]
    mcore = R.norm_text(main).replace(" ", "")
    mtokens = set(R.norm_text(main).split())

    def acceptable(s: str, strict: bool) -> bool:
        if not s or len(s) < 4 or len(s) > 30:
            return False
        if NICHE_BLOCK.search(s):
            return False
        if len(s.split()) > 6:
            return False
        if R.norm_text(s).replace(" ", "") == mcore:
            return False
        if R.is_duplicate(s, published, threshold=0.62):
            return False
        if s in used_elsewhere:
            return False
        norm = R.norm_text(s)
        if mcore not in norm.replace(" ", "") and not (mtokens & set(norm.split())):
            return False
        has_cat = bool(match_keywords(s, cat_kw))
        has_intent = any(w in s for w in INTENT_WORDS)
        if strict:
            return has_cat or has_intent
        return True

    chosen: list[str] = []
    if not cfg.get("english"):
        suggestions = ac.get(main) + ac.get(f"{main} ") + ac.get(f"{main} 방법")
        scored: list[tuple[float, str]] = []
        for s in dict.fromkeys(suggestions):
            strict = acceptable(s, True)
            if not strict and not acceptable(s, False):
                continue
            score = 0.0
            if strict:
                score += 3.0
            if any(w in s for w in INTENT_WORDS):
                score += 2.0
            if R.norm_text(s).replace(" ", "").startswith(mcore):
                score += 1.5
            extra = len(R.tokens(s)) - len(mtokens)
            score += min(len(s), 24) / 12.0 + max(extra, 0) * 0.6
            if 8 <= len(s) <= 20:
                score += 0.6
            scored.append((score, s))
        scored.sort(key=lambda x: -x[0])
        for _, s in scored:
            if any(R.similarity(s, c) >= 0.55 for c in chosen):
                continue
            chosen.append(s)
            if len(chosen) == 2:
                break
        note = "네이버 자동완성"
        if len(chosen) < 2:
            for f in niche_from_headlines(main, titles, 2):
                if len(chosen) >= 2:
                    break
                if f in chosen or any(R.similarity(f, c) >= 0.55 for c in chosen):
                    continue
                if not R.is_duplicate(f, published, threshold=0.62):
                    chosen.append(f)
            note = "자동완성(부족분 기사 표현 보완)" if chosen else "자동완성 없음"
    else:
        chosen = niche_from_headlines(main, titles, 2)
        for f in (f"{main} 2026", f"{main} guide", f"{main} explained"):
            if len(chosen) >= 2:
                break
            if f not in chosen:
                chosen.append(f)
        note = "기사 제목 반복 표현(영문) + 보완"

    for filler in (f"{main} 심층", f"{main} 전망", f"{main} 조건", f"{main} 정리"):
        if len(chosen) >= 2:
            break
        if filler in chosen:
            continue
        chosen.append(filler)
        note += " · 일부 자동 생성(확인 필요)"
    return chosen[:2], note


# ---------------------------------------------------------------- 수집
def collect(sess, log: R.SourceLog, ac: Autocomplete) -> tuple[list[dict], list[dict]]:
    trends: list[dict] = []
    for name, url in (("구글 트렌드 KR", TRENDS_KR), ("구글 트렌드 US", TRENDS_US)):
        start = time.time()
        root = fetch_xml(sess, url)
        if root is None:
            log.add(name, False, "RSS 응답 없음", 0, time.time() - start)
            continue
        items = trends_items(root)
        for it in items:
            it["geo"] = "KR" if "KR" in url else "US"
        trends.extend(items)
        log.add(name, True, f"{len(items)}건", len(items), time.time() - start)
        R.polite_sleep()

    news_by_cat: dict[str, list[dict]] = {}
    for cat, cfg in CATEGORIES.items():
        collected: list[dict] = []
        fails = 0
        start = time.time()
        for query in cfg["queries"]:
            params = {"q": query, "hl": "en-US" if cfg.get("english") else "ko",
                      "gl": "US" if cfg.get("english") else "KR",
                      "ceid": "US:en" if cfg.get("english") else "KR:ko"}
            if not cfg.get("english") and "when:" not in query:
                params["q"] = query + " when:7d"
            root = fetch_xml(sess, NEWS_SEARCH, params=params)
            if root is None:
                fails += 1
                continue
            collected.extend(news_items(root))
            R.polite_sleep(0.5, 1.0)
        news_by_cat[cat] = collected
        log.add(f"구글 뉴스 검색 · {cat}", fails < len(cfg["queries"]),
                f"{len(collected)}건(쿼리 {len(cfg['queries'])}개, 실패 {fails})",
                len(collected), time.time() - start)

    creator_advisor(sess, log)
    return trends, [{"cat": c, "items": v} for c, v in news_by_cat.items()]


# ---------------------------------------------------------------- 점수화
def build_candidates(trends: list[dict], news_groups: list[dict],
                     published: list[dict], ac: Autocomplete, now: datetime,
                     log: R.SourceLog) -> tuple[dict, list[dict]]:
    candidates: dict[str, dict] = {}
    excluded: list[dict] = []
    recent = [p for p in published if p["recent"]]

    def same_story(title: str) -> dict | None:
        for p in recent:
            if R.similarity(title, p["title"]) >= 0.5:
                return p
        return None

    def recent_overlap(main: str) -> dict | None:
        core = R.norm_text(main).replace(" ", "")
        for p in recent:
            if core and core in R.norm_text(p["title"]).replace(" ", ""):
                return p
        return None

    def ensure(main: str, cat: str, base: str) -> dict:
        key = R.norm_text(main).replace(" ", "")
        cand = candidates.get(key)
        if cand is None:
            cand = {"main": main, "base": base, "categories": {}, "trend": None,
                    "clusters": [], "headlines": [], "overlap": None}
            candidates[key] = cand
        cand["categories"].setdefault(cat, 0)
        return cand

    def specific(base: str, titles: list[str], cat: str) -> str | None:
        """분야 사전 키워드가 너무 뻔하면 기사 제목에서 구체적 표현으로 승격.

        승격도 실패하면 같은 기사 묶음의 더 구체적인 분야 키워드로 대체하고,
        그것도 없으면 블로그 주제로 쓰기엔 너무 넓으므로 후보에서 버린다.
        """
        norm = R.norm_text(base).replace(" ", "")
        generic = base.lower() in GENERIC_MAINS or norm in GENERIC_MAINS or len(norm) <= 2
        if CATEGORIES[cat].get("english") and len(base.split()) < 2:
            generic = True   # 영문 한 단어 주제(seoul, crypto…)는 범위가 너무 넓다
        if not generic:
            return base
        promo = promote_phrase(base, titles)
        if (promo and R.norm_text(promo).replace(" ", "") != norm
                and R.norm_text(promo).replace(" ", "") not in GENERIC_MAINS):
            return promo
        cfg = CATEGORIES[cat]
        alts = [(kw, w) for kw, w in match_keywords(" ".join(titles), cfg["keywords"])
                if R.norm_text(kw).replace(" ", "") not in GENERIC_MAINS
                and len(kw) > len(base)]
        if alts:
            alts.sort(key=lambda kv: (-kv[1], -len(kv[0])))
            return alts[0][0]
        return None

    # 1) 뉴스 클러스터 → 주제
    for group in news_groups:
        cat = group["cat"]
        cfg = CATEGORIES[cat]
        matched = []
        for it in group["items"]:
            hits = match_keywords(it["title"], cfg["keywords"])
            if not hits:
                continue
            it["hits"] = hits
            matched.append(it)
        for cl in cluster_news(matched):
            weight: dict[str, float] = {}
            for it in cl:
                for kw, w in it["hits"]:
                    weight[kw] = weight.get(kw, 0) + w
            if not weight:
                continue
            base = max(weight.items(), key=lambda kv: (kv[1], len(kv[0])))[0]
            titles = [it["title"] for it in cl]
            main = specific(base, titles, cat)
            if not main:
                continue

            dup = same_story(cl[0]["title"])
            if dup:
                excluded.append({"main": main, "reason": "같은 사건 발행 이력",
                                 "matched": f'{dup["blog"]} · {dup["title"][:50]}'})
                continue
            cand = ensure(main, cat, base)
            cand["clusters"].append({"cat": cat, "main": main, "items": cl,
                                     "weight": sum(weight.values())})
            cand["headlines"].extend(cl)
            cand["overlap"] = cand["overlap"] or recent_overlap(main)

    # 2) 트렌드 급상승 → 주제
    for t in trends:
        text = " ".join([t["keyword"]] + [n["title"] for n in t["news"]])
        best_cat, best_hits = None, []
        for cat, cfg in CATEGORIES.items():
            hits = match_keywords(text, cfg["keywords"])
            if cat.endswith("(영문)") and t["geo"] != "US":
                continue
            if hits and sum(w for _, w in hits) > sum(w for _, w in best_hits):
                best_cat, best_hits = cat, hits
        if not best_cat:
            continue
        cfg = CATEGORIES[best_cat]
        base = max(best_hits, key=lambda kw: kw[1])[0]
        # 급상승 검색어 자체가 구체적이면 그대로 주제로 쓴다(예: '프랑스 시위')
        words = t["keyword"].split()
        if (1 < len(words) <= 4 and kw_in(base, R.norm_text(t["keyword"]))
                and (cfg.get("english") or looks_like_phrase(t["keyword"]))):
            main = (t["keyword"].title() if cfg.get("english") else t["keyword"]).strip()
        else:
            main = specific(base, [t["keyword"]] + [n["title"] for n in t["news"]],
                            best_cat)
        if not main:
            continue
        dup = same_story(t["keyword"]) or R.is_duplicate(
            main, recent, threshold=0.72)
        if dup:
            excluded.append({"main": main, "reason": "발행 이력 중복",
                             "matched": f'{dup["blog"]} · {dup["title"][:50]}'})
            continue
        cand = ensure(main, best_cat, base)
        if not cand["trend"] or (t["traffic"] or 0) > (cand["trend"].get("traffic") or 0):
            cand["trend"] = t
        for n in t["news"]:
            if n["title"]:
                cand["headlines"].append({"title": n["title"], "url": n["url"],
                                          "source": n["source"],
                                          "published": t["published"]})
        cand["overlap"] = cand["overlap"] or recent_overlap(main)

    # 3) 점수 계산
    scored: list[dict] = []
    for cand in candidates.values():
        per_cat: dict[str, float] = {}
        for cat in cand["categories"]:
            cfg = CATEGORIES[cat]
            clusters = [c for c in cand["clusters"] if c["cat"] == cat]
            coverage = sum(len(c["items"]) for c in clusters)
            fit = sum(w for _, w in match_keywords(
                " ".join([cand["main"]] + [h["title"] for h in cand["headlines"]]),
                cfg["keywords"]))
            fit_n = min(fit / 9.0, 1.0)
            traffic_n = 0.0
            if cand["trend"] and cand["trend"].get("traffic"):
                traffic_n = min(math.log10(cand["trend"]["traffic"] + 1) / 3.0, 1.0)
            news_n = min(coverage / 5.0, 1.0)
            rec = recency_score(
                max([h["published"] for h in cand["headlines"] if h.get("published")],
                    default=None), now) if cand["headlines"] else 0.4
            score = 100 * (0.33 * fit_n + 0.27 * traffic_n + 0.22 * news_n + 0.18 * rec)
            if cfg.get("english"):
                score *= 0.92      # 영문 블로그는 부수 채널이라 가중치를 살짝 낮춘다
            per_cat[cat] = round(score, 1)
        if not per_cat:
            continue
        best_cat = max(per_cat.items(), key=lambda kv: kv[1])[0]
        scored.append({
            "main": cand["main"],
            "base": cand["base"],
            "category": best_cat,
            "score": per_cat[best_cat],
            "trend": cand["trend"],
            "clusters": [c for c in cand["clusters"] if c["cat"] == best_cat],
            "headlines": cand["headlines"],
            "overlap": cand["overlap"],
        })

    scored.sort(key=lambda c: -c["score"])
    log.add("주제 후보 점수화", True,
            f"후보 {len(scored)}건 / 중복 제외 {len(excluded)}건", len(scored))
    return {"items": scored}, excluded


def attach_niches(items: list[dict], ac: Autocomplete, published: list[dict]
                  ) -> list[dict]:
    used: set[str] = set()
    for item in items:
        niches, note = pick_niche(item["main"], ac, published, item["category"],
                                  used, item.get("headlines"))
        used.update(niches)
        item["niches"] = niches
        item["niche_note"] = note
        item["niche_evidence"] = ac.get(item["main"])[:8] \
            if not CATEGORIES[item["category"]].get("english") else []
    return items


def select_display(scored: list[dict]) -> list[dict]:
    """화면에 보여줄 주제만 골라 자동완성 호출을 아낀다(분야별 상위 + 통합 상위)."""
    idx: set[int] = set(range(min(TOP_OVERALL, len(scored))))
    for cat in CATEGORIES:
        picked = 0
        for i, it in enumerate(scored):
            if it["category"] == cat:
                idx.add(i)
                picked += 1
                if picked >= TOP_PER_CATEGORY:
                    break
    return [scored[i] for i in sorted(idx)]


# ---------------------------------------------------------------- 출력
def cell(text: str, limit: int = 60) -> str:
    """마크다운 표/목록을 깨뜨리는 문자(|, 개행)를 바꿔 준다."""
    t = (text or "").replace("|", "｜").replace("\n", " ")
    return t[:limit]


def sorted_heads(heads: list[dict], n: int | None = None) -> list[dict]:
    def key(h: dict) -> float:
        p = h.get("published")
        try:
            return p.timestamp() if p else 0.0
        except Exception:                                    # noqa: BLE001
            return 0.0
    out = sorted(heads, key=key, reverse=True)
    return out[:n] if n else out


def overall_top(items: list[dict], n: int = TOP_OVERALL) -> list[dict]:
    """통합 TOP은 분야가 골고루 섞이도록 분야별 1순위를 먼저 놓는다."""
    picked: list[dict] = []
    seen: set[int] = set()
    for cat in CATEGORIES:
        best = next((i for i in items if i["category"] == cat and i["score"] >= 35), None)
        if best is not None:
            picked.append(best)
            seen.add(id(best))
    picked.sort(key=lambda i: -i["score"])
    if len(picked) < n:
        for i in items:
            if len(picked) >= n:
                break
            if id(i) in seen:
                continue
            picked.append(i)
            seen.add(id(i))
        picked.sort(key=lambda i: -i["score"])
    return picked[:n]


def render_md(payload: dict, log: R.SourceLog, elapsed: float) -> str:
    now = R.now_kst()
    paid = payload["items"]
    lines: list[str] = []
    lines.append(f"# 📡 블로그 키워드·이슈 레이더 — {now:%Y-%m-%d %H:%M} KST")
    lines.append("")
    lines.append(f"- 실행: {now:%Y-%m-%d %H:%M:%S} (소요 {elapsed:.0f}초)")
    lines.append(f"- 수집 주제 후보 **{len(paid)}건** · 중복 제외 {len(payload['excluded'])}건")
    lines.append("- 소스: 구글 트렌드 KR/US · 구글 뉴스 분야 검색(최근 7일) · 네이버 자동완성")
    lines.append("- 묶음 발행: 각 주제마다 **메인 키워드 1개 + 틈새 키워드 2개**")
    lines.append("")

    lines.append("## 🏆 오늘의 추천 (전 분야 통합 TOP {})".format(TOP_OVERALL))
    lines.append("")
    for i, item in enumerate(overall_top(paid), 1):
        cfg = CATEGORIES[item["category"]]
        lines.append(f"**{i}. [{item['category']}] {item['main']}** — 점수 {item['score']}")
        lines.append(f"- 묶음: 메인 `{item['main']}` / 틈새 `{item['niches'][0] if len(item['niches']) > 0 else '-'}`"
                     f" · `{item['niches'][1] if len(item['niches']) > 1 else '-'}`")
        if item.get("overlap"):
            lines.append(f"- ⚠️ 최근 유사 글: {item['overlap']['title'][:60]} "
                         f"({item['overlap']['date']}) → 각도를 달리해서 쓰기")
        if item["headlines"]:
            h = sorted_heads(item["headlines"], 1)[0]
            lines.append(f"- 최근 기사: {h['title'][:90]}"
                         + (f" ({h['source']})" if h.get("source") else ""))
        lines.append("")

    lines.append("## 분야별 추천 주제")
    for cat, cfg in CATEGORIES.items():
        items = [i for i in paid if i["category"] == cat][:TOP_PER_CATEGORY]
        lines.append("")
        lines.append(f"### {cfg['emoji']} {cat}")
        lines.append(f"*대상: {cfg['targets']}*")
        if not items:
            lines.append("")
            lines.append("- 이번 회차에는 점수 기준을 넘은 새 주제가 없습니다(중복·무관 주제 제외).")
            continue
        lines.append("")
        lines.append("| # | 메인 키워드 | 점수 | 틈새 ① | 틈새 ② | 근거 |")
        lines.append("|---|---|---|---|---|---|")
        for i, item in enumerate(items, 1):
            n1 = item["niches"][0] if len(item["niches"]) > 0 else "-"
            n2 = item["niches"][1] if len(item["niches"]) > 1 else "-"
            ev = []
            if item["trend"]:
                ev.append(f"급상승 {R.fmt_num(item['trend'].get('traffic'))}")
            cov = sum(len(c["items"]) for c in item["clusters"])
            if cov:
                ev.append(f"기사 {cov}건")
            evs = ", ".join(ev) or "-"
            if item.get("overlap"):
                evs += " · 유사글 있음"
            lines.append(f"| {i} | {cell(item['main'], 28)} | {item['score']} | "
                         f"{cell(n1, 26)} | {cell(n2, 26)} | {evs} |")
        lines.append("")
        lines.append("**기사 근거 · 각도**")
        for i, item in enumerate(items, 1):
            lines.append(f"{i}. **{item['main']}** — 틈새 키워드 출처: {item['niche_note']}")
            for h in sorted_heads(item["headlines"], 3):
                when = f"{h['published']:%m-%d %H:%M}" if h.get("published") else "-"
                src = f" · {h['source']}" if h.get("source") else ""
                url = f" <{h['url']}>" if h.get("url") else ""
                lines.append(f"   - ({when}{src}) {cell(h['title'], 100)}{url}")
            if item["niche_evidence"]:
                lines.append("   - 연관검색: " + ", ".join(item["niche_evidence"][:8]))
    if payload["excluded"]:
        lines.append("")
        lines.append("## 🚫 제외된 주제 (이미 발행)")
        seen = set()
        for ex in payload["excluded"]:
            key = ex["main"]
            if key in seen:
                continue
            seen.add(key)
            lines.append(f"- `{ex['main']}` — {ex['reason']} ({ex['matched']})")
    lines.append("")
    lines.append("## 📶 소스 상태")
    lines.append("")
    lines.append(log.markdown())
    failed = log.failed()
    if failed:
        lines.append("")
        lines.append("실패 소스: " + ", ".join(f["source"] for f in failed)
                     + " → 다음 회차에 자동 재시도됩니다.")
    lines.append("")
    lines.append(f"<!-- generated by work/trend-radar/blog_radar.py at {now.isoformat()} -->")
    return "\n".join(lines)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--quiet", action="store_true")
    args = ap.parse_args()

    t0 = time.time()
    R.ensure_dirs()
    sess = R.session()
    log = R.SourceLog()
    ac = Autocomplete(sess)

    published = R.load_published_titles()
    log.add("발행 이력(notes.md)", True,
            f"{len(published)}건(최근 {sum(1 for p in published if p['recent'])}건)",
            len(published))

    trends, news_groups = collect(sess, log, ac)
    payload, excluded = build_candidates(trends, news_groups, published, ac,
                                         R.now_kst(), log)
    scored = select_display(payload["items"])
    attach_niches(scored, ac, published)
    ac.save()

    elapsed = time.time() - t0
    out = {
        "generated_at": R.now_kst().isoformat(),
        "elapsed_seconds": round(elapsed, 1),
        "items": [{
            "category": i["category"],
            "score": i["score"],
            "main_keyword": i["main"],
            "niche_keywords": i["niches"],
            "niche_source": i["niche_note"],
            "trend_traffic": (i["trend"] or {}).get("traffic"),
            "news_coverage": sum(len(c["items"]) for c in i["clusters"]),
            "headlines": [{"title": h["title"], "url": h.get("url"),
                           "source": h.get("source"),
                           "published": h["published"].isoformat() if h.get("published") else None}
                          for h in i["headlines"][:5]],
        } for i in scored],
        "excluded": excluded[:60],
        "sources": log.rows,
        "autocomplete_calls": ac.calls,
    }
    (R.OUTPUT_DIR / "radar-blog.json").write_text(
        json.dumps(out, ensure_ascii=False, indent=1), encoding="utf-8")
    md = render_md({**payload, "excluded": excluded}, log, elapsed)
    (R.OUTPUT_DIR / "radar-blog.md").write_text(md, encoding="utf-8")

    print(f"[blog_radar] 완료 {elapsed:.0f}초 · 주제 {len(scored)}건 · "
          f"중복제외 {len(excluded)}건 · 자동완성 {ac.calls}회")
    for i in scored[:5]:
        print(f"  - [{i['category']}] {i['main']} ({i['score']}) "
              f"+ {', '.join(i['niches'])}")
    print(f"  → {R.OUTPUT_DIR / 'radar-blog.md'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
