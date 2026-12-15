#!/usr/bin/env python3
"""매일 기사·블로그 초안 자동 생성 (Gemini REST API, 표준 라이브러리만 사용)

인사이트 브리프(웹진) 3개 분야 × 1편, 구글 블로그 6곳 × 1편의 **초안**을
`drafts/{YYYY-MM-DD}/` 아래에 만든다. 발행은 하지 않는다(pickle 쪽 예약 작업이
초안을 검토·수정해 발행하는 2단계 구조).

입력 자료
  - trend-radar/output/radar-blog.json  (매일 06:40 KST 레이더가 커밋)
  - 구글 뉴스 RSS (분야별 최근 7일) — 레이더에 없는 분야(AI·테크, 무역·원자재 등) 보완
  - 직전 7일 drafts/*/blogger/*.json 제목 — 같은 블로그에 같은 주제가 반복되지 않게

출력
  drafts/{YYYY-MM-DD}/
    index.md                     오늘 초안 요약(사람이 읽는 목차)
    run-meta.json                모델·소요시간·실패 내역
    webzine/{section}.json/.html 경제·금융 / AI·테크 / 무역·원자재
    blogger/{blog}.json/.md      jjongfather · jjongpapa · easycoinwalk ·
                                 vitalyears10 · retirement-note · beatsandstreetskorea

환경변수
  GEMINI_API_KEY      (선택) Google AI Studio API 키 — 유료 크레딧
  GEMINI_MODEL        (선택) 첫 시도 모델. 기본 gemini-3.5-flash → 실패 시 폴백 체인
  GROQ_API_KEY        (선택) 무료 1순위 엔진
  OPENROUTER_API_KEY  (선택) Groq 한도 소진 시 무료 폴백(meta/muse-ember-1.1:free)
  (GEMINI/GROQ/OPENROUTER 중 하나는 있어야 합니다)
  DRAFT_DATE       (선택) YYYY-MM-DD. 기본 오늘(KST)

사용법
  python3 scripts/generate_daily_drafts.py
  python3 scripts/generate_daily_drafts.py --only webzine --section ai
  python3 scripts/generate_daily_drafts.py --only blogger --blog jjongpapa
  python3 scripts/generate_daily_drafts.py --date 2026-11-26 --workers 3
"""
from __future__ import annotations

import base64
import argparse
import json
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from pathlib import Path

KST = timezone(timedelta(hours=9))
ROOT = Path(__file__).resolve().parents[1]
DRAFTS_DIR = ROOT / "drafts"
RADAR_JSON = ROOT / "trend-radar" / "output" / "radar-blog.json"
API_ROOT = "https://generativelanguage.googleapis.com/v1beta"
UA = "Mozilla/5.0 (compatible; pickle-automation-drafts/1.0; +https://insightbriefnews.com)"

# 무료/저비용 모델 폴백 체인. 앞에서부터 시도하고 404/403(모델 없음·권한)이면 다음으로.
MODEL_CHAIN = [
    "gemini-3.5-flash",
    "gemini-flash-lite-latest",
    "gemini-3.1-flash-lite",
    "gemini-2.5-flash",
]

COMMUNITY_LINKS_KO = (
    '카카오톡 오픈채팅(인사이트브리핑): <a href="https://open.kakao.com/o/prc7jqYi">open.kakao.com/o/prc7jqYi</a> · '
    '텔레그램 채널(블록브리핑): <a href="https://t.me/blockbrief_kr">t.me/blockbrief_kr</a>'
)
COMMUNITY_LINKS_EN = (
    'Join the reader chat — KakaoTalk open chat (Insight Brief): '
    '<a href="https://open.kakao.com/o/prc7jqYi">open.kakao.com/o/prc7jqYi</a> · '
    'Telegram (Block Brief): <a href="https://t.me/blockbrief_kr">t.me/blockbrief_kr</a>'
)

# 공개 콘텐츠에 절대 나오면 안 되는 문자열 (사용자 지시: 신상·실제 회사·거주지 비노출)
DENYLIST = [
    # 공개 저장소 노출 방지: 신상·연락처 금지 문자열은 평문 대신 base64로만 두고 여기서 디코드합니다.
    base64.b64decode(_s).decode("utf-8") for _s in (
        "7JyI7Iqk66mU7J2065Oc", "67mE7Jeg7J247YSw64K07IWU64Kg", "67mE7Jeg7J247YSw64K07IWU64SQ", "67mE7Jeg7JWE7J20",
        "Qk3snbjthLDrgrTshZTrgqA=", "Qk0gSW50ZXJuYXRpb25hbA==", "7J207KKF6re8", "7J207IiY7ZiE",
        "7J207KeA7Jyk", "67Cx7ISd64+Z", "7J287IKw64+Z6rWs", "aG9wcGUwMA==",
        "ODI4OC04NjU4", "ODI4ODg2NTg=", "6rCc7J247ZqM7IOd", "7Iuk7JeF6riJ7Jes",
    )
]
PLACEHOLDER_PATTERNS = [r"\{\{.*?\}\}", r"\bTODO\b", r"\bTBD\b", r"lorem ipsum", r"\bXXX\b", r"\[INSERT"]

# ---------------------------------------------------------------- webzine 분야
WEBZINE_SECTIONS = [
    {
        "id": "economy",
        "category": "economy",
        "label": "경제·금융",
        "role": "경제·금융팀",
        "radar_match": ["블록브리핑", "코인·생활재테크", "경제"],
        "news_ko": ["금리 OR 환율", "물가 OR 증시"],
        "news_en": ["Federal Reserve OR interest rates", "inflation OR Korean economy"],
        "cover_words": ["RATES", "FLOWS", "MARGIN", "DEBT", "YIELD"],
        "angle": "한국 가계·기업의 실제 숫자(금리·환율·물가·대출)로 오늘 시장이 어디에 서 있는지, "
                 "확인된 수치와 아직 확인되지 않은 부분을 나눠 설명한다.",
    },
    {
        "id": "ai",
        "category": "ai",
        "label": "AI·테크",
        "role": "AI·테크팀",
        "radar_match": ["AI", "테크", "기술"],
        "news_ko": ["인공지능 OR AI 반도체", "데이터센터 OR 빅테크"],
        "news_en": ["AI model OR semiconductor", "data center OR Big Tech"],
        "cover_words": ["MODEL", "SILICON", "AGENTS", "COMPUTE", "BENCH"],
        "angle": "발표된 모델·칩·서비스의 실제 수치(가격·성능·전력·지연)를 기준으로 "
                 "현장에서 무엇이 달라지는지, 과장과 사실을 구분해 쓴다.",
    },
    {
        "id": "trade",
        "category": "trade",
        "label": "무역·원자재",
        "role": "무역·원자재팀",
        "radar_match": ["무역", "원자재", "시황"],
        "news_ko": ["원자재 OR 구리", "원유 OR 관세"],
        "news_en": ["commodities OR copper", "oil OR tariffs shipping"],
        "cover_words": ["FREIGHT", "SPREAD", "CARGO", "MILL", "TARIFF"],
        "angle": "원자재 가격·운임·관세의 실제 고시 수치와 계약 조건이 국내 수입·제조 현장의 "
                 "원가에 어떻게 옮겨 붙는지 계산해 보여준다.",
    },
]

# ---------------------------------------------------------------- 블로그 6곳
BLOG_PROFILES = [
    {
        "id": "jjongfather",
        "domain": "jjongfather.blogspot.com",
        "name": "쫑이아빠 여행",
        "language": "ko",
        "audience": "40~60대 한국인 여행자, 반려견(시츄)과 함께 국내·해외를 다니려는 사람",
        "field": "여행 실전 — 항공권·숙소·동반 규정·예산·동선. 실제 결제 화면 숫자와 현장에서 겪은 불편을 근거로 쓴다.",
        "radar_match": ["여행"],
        "news_ko": ["항공권 OR 유류할증료", "유럽여행 OR 숙소"],
        "news_en": ["Europe travel OR flights", "hotel prices"],        "differentiate": "정보 나열이 아니라 '20일에 여섯 도시 vs 한 도시에 살기'처럼 실제 단가를 계산해 판단을 보여주는 글.",
        "labels": ["여행", "유럽여행", "여행준비", "반려견여행"],
    },
    {
        "id": "jjongpapa",
        "domain": "jjongpapa.blogspot.com",
        "name": "쫑이 아빠 가상자산",
        "language": "ko",
        "audience": "가상자산과 거시 흐름을 스스로 판단하려는 40~60대 개인 투자자",
        "field": "가상자산·온체인·거시 해설. 가격 전망을 단정하지 않고 자금 흐름·규제·수급 데이터로 설명한다.",
        "radar_match": ["블록브리핑", "코인"],
        "news_ko": ["비트코인 OR 이더리움", "가상자산 OR 코인 규제"],
        "news_en": ["bitcoin OR ethereum", "crypto ETF flows"],
        "differentiate": "같은 날 easycoinwalk(영문)가 다루는 소재와 겹치지 않게, 한국 투자자 관점(원화·거래소·세제)으로 각도를 잡는다.",
        "labels": ["가상자산", "비트코인", "매크로", "온체인"],
    },
    {
        "id": "easycoinwalk",
        "domain": "easycoinwalk.blogspot.com",
        "name": "Easy Coin Walk",
        "language": "en",
        "audience": "Global English-speaking readers who want plain-language crypto and macro analysis",
        "field": "Original English crypto/macro insight — on-chain data, ETF flows, regulation, market structure. "
                 "Never a translation of the Korean crypto blog.",
        "radar_match": ["글로벌·문화", "코인"],
        "news_ko": None,
        "news_en": ["bitcoin OR ethereum", "crypto market OR ETF flows"],
        "differentiate": "Pick a market-structure or data angle (flows, funding, liquidity) that a Korean-language "
                         "retail piece would not cover the same day.",
        "labels": ["crypto", "bitcoin", "market structure", "macro"],
    },
    {
        # 2026-11-26 수정: vitalyears10.blogspot.com 은 존재하지 않는 주소(404).
        # 실제 건강 블로그는 jjongfather1.blogspot.com(쫑이아빠 건강). id는 기존 초안 이력
        # (recent_topics) 연결을 위해 그대로 둔다.
        "id": "vitalyears10",
        "domain": "jjongfather1.blogspot.com",
        "name": "VITAL YEARS",
        "language": "ko",
        "audience": "50~70대, 또는 부모 세대 건강을 챙기는 40대",
        "field": "생활 건강 — 중년 체력·근감소·혈관·수면·식습관. 병원 진료를 대신하지 않는다는 선을 지키고 "
                 "공식 가이드라인 수치를 근거로 쓴다.",
        "radar_match": ["건강"],
        "news_ko": ["근감소 OR 콜레스테롤", "혈압 OR 수면"],
        "news_en": ["muscle loss OR cholesterol", "blood pressure OR sleep health"],
        "differentiate": "검진 결과표·약값·운동 시간처럼 실제 생활에서 확인 가능한 숫자로 시작하는 글.",
        "labels": ["건강", "중년건강", "생활습관", "운동"],
    },
    {
        # 2026-11-26 수정: retirement-note.blogspot.com 은 존재하지 않는 주소(404).
        # 실제 재테크 블로그는 easymoneyeasyfund.blogspot.com(쉬운 경제, 쉬운 재테크).
        "id": "retirement-note",
        "domain": "easymoneyeasyfund.blogspot.com",
        "name": "The Retirement Channel",
        "language": "ko",
        "audience": "은퇴를 5~15년 앞둔 50~60대, 노후 현금흐름을 계산하는 사람",
        "field": "노후 재무 — 연금(국민·퇴직·IRP)·건강보험료·연말정산·주거비. 제도 기준일과 한도를 정확히 적는다.",
        "radar_match": ["코인·생활재테크"],
        "news_ko": ["국민연금 OR IRP", "연말정산 OR 건강보험료"],
        "news_en": ["retirement OR pension Korea", "national pension Korea"],
        "differentiate": "'얼마 받나'가 아니라 '언제·어떤 조건에서 얼마가 빠져나가나'를 계산하는 글.",
        "labels": ["노후준비", "연금", "연말정산", "재테크"],
    },
    {
        "id": "beatsandstreetskorea",
        "domain": "beatsandstreetskorea.blogspot.com",
        "name": "Beats & Streets Korea",
        "language": "en",
        "audience": "Foreign readers curious about Korean pop culture, street life and local travel",
        "field": "Korean pop culture, street-level lifestyle and local travel, written for readers outside Korea "
                 "with first-hand detail and verifiable numbers (fares, dates, ticket prices).",
        "radar_match": ["글로벌·문화"],
        "news_ko": None,
        "news_en": ["Korea travel OR Seoul", "K-pop OR Korean culture"],
        "differentiate": "Give a scene a foreign reader cannot get from a press release: a queue, a fare, a "
                         "closing time, a specific street.",
        "labels": ["Korea", "Seoul", "culture", "travel"],
    },
]

WRITING_RULES_KO = """
[사람이 쓴 글처럼 — 절대 금지]
- "요즘 ~에 관심이 많으시죠?", "오늘은 ~에 대해 알아보겠습니다", "결론적으로 ~이 중요합니다" 같은 상투적 도입·마무리.
- 1·2·3·4로만 늘어놓는 요약 나열. 문단으로 풀어 쓴다.
- 확인되지 않은 수치·인용문·인물 발언 창작. 제공된 자료에 없는 숫자는 쓰지 말고 "확인되지 않음"으로 남긴다.
- AI 티 나는 대칭 문장("A는 X, B는 Y")의 남용, 같은 어미 반복, 과장된 감탄.
- 광고성 과장, 투자·치료 권유("지금 사야 한다", "이 약을 먹으면 낫는다"), 클릭베이트.

[구조]
- 첫 문장에서 인사 없이 손해/이득·숫자·핵심 질문으로 시작한다(첫 3초 규칙).
- H2 소제목은 검색 질문 형태로 쓰고, 소제목 바로 다음 첫 문장에 답/결론을 먼저 쓴다.
- 한 글에 핵심 질문 축 하나만 깊게. 날짜·가격·한도·경로 같은 구체 수치를 넣는다.
- **모든 H2 절에 근거 자료의 구체 사실(수치·날짜·기관명·제품명·금액)을 최소 1개씩 넣는다.**
  그 절에 쓸 자료가 없으면 다른 절을 줄이고, 억지 추론으로 채우지 않는다.
- 본문의 60% 이상을 자료에 나온 구체 사실로 채운다. 추상적 현상 설명만 이어지는 문단은 지운다.
- 금지 표현: "비상이 걸렸다", "깊어지고 있다", "귀추가 주목된다", "눈치싸움", "외줄타기",
  "~할 것으로 보인다"(근거 없는 전망), "주목받고 있다", "중요성이 커지고 있다". 같은 말을 바꿔 반복하지 않는다.
- 장점과 솔직한 한계("이런 사람에게는 맞지 않습니다")를 모두 쓴다.
- 마크다운 표는 쓰지 않는다(웹진 렌더러가 표를 지원하지 않음). 목록으로 대신한다.
- 문단은 2~4문장. 모바일 40대 이상 가독성 기준.
"""

WRITING_RULES_EN = """
[Write like a person, not a content farm]
- No "In today's world...", "Let's dive in", "In conclusion, it is important to...".
- No numbered listicle that replaces paragraphs. Use prose paragraphs of 2-4 sentences.
- Never invent numbers, quotes or statistics. If a figure is not in the supplied material, write
  "not confirmed in the sources provided" instead.
- Start with a concrete loss, gain, number or question in the first sentence.
- H2 headings phrased as the question a reader would search; answer it in the first sentence below.
- Every H2 section must contain at least one concrete fact from the supplied material (a number,
  a date, an institution, a product, a price). If none exists for that section, drop the section
  instead of padding it with speculation.
- At least 60% of the body should be concrete facts from the sources, not abstract commentary.
- Banned: "it is worth noting", "the landscape is shifting", "stakeholders must adapt",
  "attention is turning to", "could potentially reshape", repetitive restatement of the same point.
- Include dates, prices, limits, routes. State limitations and who this is NOT for.
- No markdown tables. No hype, no investment or medical advice.
"""

# ---------------------------------------------------------------- utilities


def kst_now() -> datetime:
    return datetime.now(KST)


def http_get(url: str, timeout: int = 30, retries: int = 2) -> bytes:
    last = None
    for attempt in range(retries + 1):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": "*/*"})
            with urllib.request.urlopen(req, timeout=timeout) as r:
                return r.read()
        except Exception as exc:  # noqa: BLE001
            last = exc
            if attempt < retries:
                time.sleep(2 * (attempt + 1))
    raise RuntimeError(f"GET 실패 {url}: {last}")


def strip_tags(text: str) -> str:
    return re.sub(r"<[^>]+>", "", text or "").strip()


def fetch_google_news(query: str, hl: str = "ko", gl: str = "KR", ceid: str = "KR:ko",
                      limit: int = 8, period: str = "7d") -> list[dict]:
    """구글 뉴스 RSS 검색. 실패하면 빈 목록(레이더 자료만으로 진행)."""
    q = urllib.parse.quote(f"{query} when:{period}")
    url = f"https://news.google.com/rss/search?q={q}&hl={hl}&gl={gl}&ceid={ceid}"
    try:
        raw = http_get(url, timeout=25)
    except Exception as exc:  # noqa: BLE001
        print(f"  ! 뉴스 RSS 실패({query}): {exc}", file=sys.stderr)
        return []
    out, seen = [], set()
    try:
        root = ET.fromstring(raw)
    except ET.ParseError:
        return []
    for item in root.iter("item"):
        title = strip_tags(item.findtext("title") or "")
        link = (item.findtext("link") or "").strip()
        pub = item.findtext("pubDate") or ""
        src = item.find("{*}source")
        source = strip_tags(src.text) if src is not None and src.text else ""
        if not title or title in seen:
            continue
        seen.add(title)
        # 제목 끝의 " - 매체" 중복 제거
        if source and title.endswith(" - " + source):
            title = title[: -(len(source) + 3)]
        published = ""
        if pub:
            try:
                published = datetime.strptime(pub, "%a, %d %b %Y %H:%M:%S %Z").replace(tzinfo=timezone.utc).astimezone(KST)
                published = published.strftime("%Y-%m-%d %H:%M")
            except ValueError:
                published = pub[:22]
        out.append({"title": title, "url": link, "source": source, "published": published})
        if len(out) >= limit:
            break
    return out


def load_radar() -> tuple[list[dict], str]:
    if not RADAR_JSON.exists():
        return [], ""
    try:
        data = json.loads(RADAR_JSON.read_text(encoding="utf-8"))
        return data.get("items", []), data.get("generated_at", "")
    except Exception as exc:  # noqa: BLE001
        print(f"  ! 레이더 JSON 읽기 실패: {exc}", file=sys.stderr)
        return [], ""


def radar_items_for(matches: list[str], radar: list[dict], limit: int = 4) -> list[dict]:
    picked = []
    for item in radar:
        cat = item.get("category", "")
        if any(m in cat for m in matches):
            picked.append(item)
        if len(picked) >= limit:
            break
    return picked


def build_source_pool(profile: dict, radar: list[dict]) -> list[dict]:
    """한 초안에 제공할 근거 자료 목록 [S1]...[Sn]."""
    pool: list[dict] = []
    for item in radar_items_for(profile.get("radar_match", []), radar, limit=3):
        kw = item.get("main_keyword", "")
        niche = ", ".join(item.get("niche_keywords", [])[:2])
        note = f"레이더 키워드: {kw}" + (f" (틈새: {niche})" if niche else "")
        for h in (item.get("headlines") or [])[:3]:
            pool.append({
                "title": h.get("title", ""),
                "url": h.get("url", ""),
                "source": h.get("source", ""),
                "published": (h.get("published") or "")[:16].replace("T", " "),
                "note": note,
            })
    ko_queries = profile.get("news_ko") or []
    if isinstance(ko_queries, str):
        ko_queries = [ko_queries]
    for q in ko_queries:
        for h in fetch_google_news(q, limit=4):
            pool.append({**h, "note": "구글 뉴스(최근 7일)"})
    en_queries = profile.get("news_en") or []
    if profile.get("language") == "en" or en_queries:
        if isinstance(en_queries, str):
            en_queries = [en_queries]
        for q in en_queries:
            for h in fetch_google_news(q, hl="en-US", gl="US", ceid="US:en", limit=4):
                pool.append({**h, "note": "Google News (last 7 days)"})
    # 제목 중복 제거
    seen, uniq = set(), []
    for s in pool:
        key = re.sub(r"\s+", "", s["title"])[:60]
        if not key or key in seen:
            continue
        seen.add(key)
        uniq.append(s)
    if not uniq:
        # 최후 폴백: 레이더 전체 헤드라인(분야 무관). 근거 없는 생성을 막기 위해 남긴다.
        for item in radar[:8]:
            for h in (item.get("headlines") or [])[:2]:
                uniq.append({
                    "title": h.get("title", ""), "url": h.get("url", ""),
                    "source": h.get("source", ""),
                    "published": (h.get("published") or "")[:16].replace("T", " "),
                    "note": f"레이더 대체 자료({item.get('category','')})",
                })
    return uniq[:14]


def format_sources(pool: list[dict]) -> str:
    lines = []
    for i, s in enumerate(pool, 1):
        lines.append(f"[S{i}] ({s.get('published') or '날짜 미상'} · {s.get('source') or '출처 미상'}) "
                     f"{s['title']}\n      {s['url']}")
    return "\n".join(lines)


def recent_topics(blog_id: str, days: int = 7) -> list[str]:
    titles = []
    if not DRAFTS_DIR.exists():
        return titles
    for folder in sorted(DRAFTS_DIR.iterdir(), reverse=True):
        if not folder.is_dir():
            continue
        f = folder / "blogger" / f"{blog_id}.json"
        if f.exists():
            try:
                data = json.loads(f.read_text(encoding="utf-8"))
                if data.get("title"):
                    titles.append(f"{folder.name}: {data['title']}")
            except Exception:  # noqa: BLE001
                continue
        if len(titles) >= days:
            break
    return titles


# ---------------------------------------------------------------- Gemini


class GeminiError(RuntimeError):
    pass


def call_gemini(prompt: str, max_output_tokens: int, model_chain: list[str],
                json_mode: bool = True, temperature: float = 0.85) -> tuple[str, str]:
    api_key = os.environ.get("GEMINI_API_KEY", "").strip()
    if not api_key:
        raise GeminiError("GEMINI_API_KEY 가 설정되지 않았습니다.")
    payload = {
        "contents": [{"role": "user", "parts": [{"text": prompt}]}],
        "generationConfig": {
            "temperature": temperature,
            "topP": 0.95,
            "maxOutputTokens": max_output_tokens,
            "thinkingConfig": {"thinkingBudget": 0},
        },
        "safetySettings": [
            {"category": c, "threshold": "BLOCK_ONLY_HIGH"} for c in [
                "HARM_CATEGORY_HARASSMENT", "HARM_CATEGORY_HATE_SPEECH",
                "HARM_CATEGORY_SEXUALLY_EXPLICIT", "HARM_CATEGORY_DANGEROUS_CONTENT",
            ]
        ],
    }
    if json_mode:
        payload["generationConfig"]["responseMimeType"] = "application/json"

    errors = []
    for model in model_chain:
        url = f"{API_ROOT}/models/{model}:generateContent?key={urllib.parse.quote(api_key)}"
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        for attempt in range(3):
            try:
                req = urllib.request.Request(url, data=body, headers={"Content-Type": "application/json"})
                with urllib.request.urlopen(req, timeout=240) as r:
                    data = json.loads(r.read().decode("utf-8"))
                cand = (data.get("candidates") or [{}])[0]
                text = "".join(p.get("text", "") for p in (cand.get("content") or {}).get("parts", []))
                if not text.strip():
                    raise GeminiError(f"빈 응답(finishReason={cand.get('finishReason')})")
                return text, model
            except urllib.error.HTTPError as exc:
                code = exc.code
                detail = ""
                try:
                    detail = exc.read().decode("utf-8", "replace")[:300]
                except Exception:  # noqa: BLE001
                    pass
                errors.append(f"{model} HTTP {code}: {detail}")
                if code in (400, 403, 404):
                    break  # 이 모델은 못 씀 → 다음 모델
                if code in (429, 500, 503, 504):
                    if attempt >= 1:
                        # 같은 모델을 오래 붙잡지 않고 다음 모델로 부하를 나눈다(무료 쿼터는 모델별로 다르다)
                        print(f"  · {model} HTTP {code} — 다음 모델로 전환", file=sys.stderr)
                        break
                    wait = [8, 20, 35][attempt]
                    print(f"  · {model} HTTP {code} — {wait}s 후 재시도", file=sys.stderr)
                    time.sleep(wait)
                    continue
                break
            except Exception as exc:  # noqa: BLE001
                errors.append(f"{model} {type(exc).__name__}: {exc}")
                time.sleep(8 * (attempt + 1))
                continue
    raise GeminiError("모든 모델 시도 실패: " + " | ".join(errors[-4:]))


def extract_json(text: str) -> dict:
    """모델이 JSON 앞뒤에 텍스트를 붙이거나 객체를 두 번 출력해도 가장 큰 객체를 건져낸다."""
    t = re.sub(r"^```(?:json)?\s*", "", text.strip())
    t = re.sub(r"\s*```$", "", t)
    dec = json.JSONDecoder()
    found: list[dict] = []
    i = 0
    while True:
        i = t.find("{", i)
        if i < 0:
            break
        try:
            obj, end = dec.raw_decode(t, i)
            if isinstance(obj, dict):
                found.append(obj)
            i = max(end, i + 1)
        except json.JSONDecodeError:
            i += 1
    if not found:
        raise ValueError("응답에서 JSON 객체를 찾지 못했습니다")
    return max(found, key=lambda o: sum(len(str(v)) for v in o.values()))


# ---------------------------------------------------------------- 엔진 선택 (Gemini → Groq → OpenRouter)


def call_model(prompt: str, max_output_tokens: int, model_chain: list[str],
               json_mode: bool = True, temperature: float = 0.85,
               purpose: str = "blog") -> tuple[str, str]:
    """초안 하나를 만든다. Gemini 유료 크레딧이 막혔거나 DRAFTS_ENGINE=groq 이면
    무료 엔진으로 넘어간다 — 2026-11-29 Gemini 선불 소진(HTTP 402) 대응.
    무료 엔진은 llm_client 가 Groq → OpenRouter(meta/muse-ember-1.1:free) 순으로 처리한다."""
    engine = os.environ.get("DRAFTS_ENGINE", "auto").strip().lower()
    has_free = bool(os.environ.get("GROQ_API_KEY", "").strip() or os.environ.get("OPENROUTER_API_KEY", "").strip())
    has_gemini = bool(os.environ.get("GEMINI_API_KEY", "").strip())

    if engine != "groq" and has_gemini:
        try:
            return call_gemini(prompt, max_output_tokens, model_chain, json_mode, temperature)
        except GeminiError as exc:
            if not has_free:
                raise
            if engine == "gemini":
                raise
            print(f"  · Gemini 실패({str(exc)[:120]}) — 무료 엔진(Groq/OpenRouter)으로 전환", file=sys.stderr)
    if not has_free:
        raise GeminiError("GEMINI_API_KEY 와 GROQ_API_KEY, OPENROUTER_API_KEY 가 모두 없습니다.")
    from llm_client import call_llm as _free
    return _free(prompt, max_output_tokens=max_output_tokens, json_mode=json_mode,
                 temperature=temperature, purpose=purpose)


# ---------------------------------------------------------------- 검수


def count_words(text: str) -> int:
    return len(re.findall(r"[A-Za-z0-9가-힣]+", text))


def count_chars_no_space(text: str) -> int:
    return len(re.sub(r"\s+", "", text))


def find_violations(payload) -> list[str]:
    blob = json.dumps(payload, ensure_ascii=False) if not isinstance(payload, str) else payload
    found = [w for w in DENYLIST if w in blob]
    for pat in PLACEHOLDER_PATTERNS:
        m = re.search(pat, blob, re.I)
        if m:
            found.append(f"placeholder:{m.group(0)[:20]}")
    if re.search(r"0?1[0-9]-?\d{3,4}-?\d{4}", blob):
        found.append("전화번호")
    if re.search(r"[\w.+-]+@(gmail|naver|daum|kakao)\.com", blob):
        found.append("이메일주소")
    return found


def pick_sources(pool: list[dict], indices) -> list[dict]:
    out = []
    if isinstance(indices, list):
        for idx in indices:
            try:
                i = int(idx)
            except (TypeError, ValueError):
                continue
            if 1 <= i <= len(pool):
                s = pool[i - 1]
                out.append({"name": f"{s.get('source') or '출처'} — {s['title']}", "url": s["url"]})
    if not out:
        out = [{"name": f"{s.get('source') or '출처'} — {s['title']}", "url": s["url"]} for s in pool[:3]]
    # URL 중복 제거
    seen, uniq = set(), []
    for s in out:
        if s["url"] in seen:
            continue
        seen.add(s["url"])
        uniq.append(s)
    return uniq


# ---------------------------------------------------------------- markdown → html

def md_to_html(md: str) -> str:
    out, in_list, in_quote = [], False, False
    for raw in md.split("\n"):
        line = raw.rstrip()
        if in_list and not line.lstrip().startswith(("- ", "* ")):
            out.append("</ul>")
            in_list = False
        if in_quote and not line.startswith(">"):
            out.append("</blockquote>")
            in_quote = False
        if not line.strip():
            continue
        img = re.match(r"!\[(.*?)\]\((.*?)\)", line.strip())
        if img:
            out.append(f'<figure><img src="{img.group(2)}" alt="{img.group(1)}">'
                       f'<figcaption>{img.group(1)}</figcaption></figure>')
            continue
        if line.startswith("### "):
            out.append(f"<h3>{inline(line[4:])}</h3>")
        elif line.startswith("## "):
            out.append(f"<h2>{inline(line[3:])}</h2>")
        elif line.startswith("# "):
            out.append(f"<h2>{inline(line[2:])}</h2>")
        elif line.lstrip().startswith(("- ", "* ")):
            if not in_list:
                out.append("<ul>")
                in_list = True
            out.append(f"<li>{inline(line.lstrip()[2:])}</li>")
        elif line.startswith(">"):
            if not in_quote:
                out.append("<blockquote>")
                in_quote = True
            out.append(f"<p>{inline(line[1:].strip())}</p>")
        else:
            out.append(f"<p>{inline(line)}</p>")
    if in_list:
        out.append("</ul>")
    if in_quote:
        out.append("</blockquote>")
    return "\n".join(out)


def inline(text: str) -> str:
    text = re.sub(r"\*\*(.+?)\*\*", r"<strong>\1</strong>", text)
    text = re.sub(r"(?<!\*)\*(?!\*)(.+?)(?<!\*)\*(?!\*)", r"<em>\1</em>", text)
    text = re.sub(r"\[(.+?)\]\((https?://[^\s)]+)\)", r'<a href="\2">\1</a>', text)
    return text


# ---------------------------------------------------------------- 웹진 초안

WEBZINE_PROMPT = """당신은 탐사 웹진 '인사이트 브리프'(insightbriefnews.com)의 {label} 담당 기자다.\n오늘 {date} 자 {label} 기사 초안 1편을 한국어로 쓴다.\n\n[이 기사의 각도]\n{angle}\n\n[근거 자료 — 이 목록 밖의 사실·수치·인용은 쓰지 않는다]\n{sources}\n\n[작성 규칙]{rules}\n- 분량: 본문 한국어 1,900~2,600자(공백 제외 1,600자 이상), H2 소제목 4~6개.\n- deck: 2~3문장, 숫자 최소 1개 포함.\n- summary: 3문장(각 60~120자), 본문의 사실 요약.\n- tags: 6~10개(고유명사·지표명 위주).\n- cover: {{\"label\": \"{label_en} FILE NN\", \"word\": \"영문 대문자 키워드 1개\"}}.\n- i18n: en·ja·zh 각각 title, deck, summary(3개), tags, authorRole. 직역이 아니라 그 언어권 독자가\n  자연스럽게 읽는 제목·문장으로 쓴다. 단 **한국어 제목·부제와 같은 사실(방향·수치·기관)을 담아야 한다**\n  (원문이 '18% 급락'이면 다른 언어도 하락으로 쓴다). 본문 번역은 넣지 않는다.\n- fact_check: 자료로 확인한 사실 3~5개와, 자료에 없어 단정하지 않은 부분 1~3개를 각각 한 줄로.\n- source_indices: 실제로 근거로 쓴 [S#] 번호 배열(최소 2개).\n\n[절대 금지 — 신상·회사 비노출]\n실제 개인 이름, 실제 회사명, 특정 동네·주소, 연락처, 특정 개인의 재무 상황을 쓰지 않는다.\n등장이 필요하면 '○○상사', '한 중소 수입업체', '서울 외곽 물류센터'처럼 일반화한다.\n\n[출력] 아래 키만 가진 JSON 하나만 출력한다. 다른 설명 텍스트는 넣지 않는다.\n{{\"title\": \"\", \"deck\": \"\", \"summary\": [\"\", \"\", \"\"], \"body_markdown\": \"\", \"tags\": [], \"cover\": {{\"label\": \"\", \"word\": \"\"}},\n \"read_minutes\": 7, \"i18n\": {{\"en\": {{\"title\": \"\", \"deck\": \"\", \"summary\": [\"\", \"\", \"\"], \"tags\": [], \"authorRole\": \"\"}},\n \"ja\": {{\"title\": \"\", \"deck\": \"\", \"summary\": [\"\", \"\", \"\"], \"tags\": [], \"authorRole\": \"\"}},\n \"zh\": {{\"title\": \"\", \"deck\": \"\", \"summary\": [\"\", \"\", \"\"], \"tags\": [], \"authorRole\": \"\"}}}},\n \"fact_check\": [], \"source_indices\": []}}"""

SECTION_LABEL_EN = {"economy": "ECON", "ai": "TECH", "trade": "TRADE"}


def slugify(text: str, fallback: str = "draft") -> str:
    s = re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")
    return (s or fallback)[:60]


def generate_webzine(section: dict, radar: list[dict], date: str, models: list[str]) -> dict:
    pool = build_source_pool(section, radar)
    if not pool:
        raise RuntimeError(f"{section['label']}: 근거 자료를 하나도 못 모았습니다(레이더·RSS 모두 실패).")
    prompt = WEBZINE_PROMPT.format(
        label=section["label"], label_en=SECTION_LABEL_EN[section["id"]], date=date,
        angle=section["angle"], sources=format_sources(pool), rules=WRITING_RULES_KO,
    )
    notes: list[str] = []
    final_problems: list[str] = []
    data, used_model = None, ""
    best: tuple | None = None
    for attempt in range(3):
        text, used_model = call_model(prompt if attempt == 0 else prompt + "\n\n[재작성 지시] " + notes[-1],
                                      max_output_tokens=12000, model_chain=models, purpose="blog")
        try:
            data = extract_json(text)
        except Exception as exc:  # noqa: BLE001
            final_problems = [f"JSON 파싱 실패: {exc}"]
            notes.append("응답이 JSON이 아니었습니다. 설명 없이 JSON 객체 하나만 다시 출력하세요.")
            print(f"  · 웹진 {section['id']} JSON 파싱 실패 — 재시도", file=sys.stderr)
            continue
        body = data.get("body_markdown", "")
        problems = []
        if count_chars_no_space(body) < 1500:
            problems.append(f"본문이 너무 짧습니다(공백 제외 {count_chars_no_space(body)}자). 1,900~2,600자로 다시 쓰세요.")
        violations = find_violations(data)
        if violations:
            problems.append("다음 표현이 들어갔습니다: " + ", ".join(violations) + ". 실제 인물·회사·지역·연락처를 모두 일반화해 다시 쓰세요.")
        final_problems = problems
        score = (len(violations), -len(body))     # 금지어 없고 가장 긴 시도를 남긴다
        if best is None or score < best[0]:
            best = (score, data, problems)
        if not problems:
            break
        notes.append(" ".join(problems))
        print(f"  · 웹진 {section['id']} 재작성: {notes[-1][:120]}", file=sys.stderr)
    if not data:
        raise RuntimeError(f"{section['label']}: 생성 실패")
    if best is not None and best[1] is not data:
        data, final_problems = best[1], best[2]

    title_slug = data.get("title", "")
    ascii_hint = re.sub(r"[^A-Za-z0-9 ]", " ", data.get("i18n", {}).get("en", {}).get("title", ""))
    art_id = f"{slugify(ascii_hint or title_slug, section['id'])}-{date}"
    fact = data.get("fact_check") or []
    out = {
        "id": art_id,
        "category": section["category"],
        "section": section["label"],
        "date": date,
        "language": "ko",
        "author": "인사이트 브리프 편집실",
        "authorRole": section["role"],
        "title": data.get("title", "").strip(),
        "deck": data.get("deck", "").strip(),
        "summary": data.get("summary", []),
        "body_markdown": data.get("body_markdown", "").strip(),
        "tags": data.get("tags", []),
        "cover": data.get("cover", {"label": f"{SECTION_LABEL_EN[section['id']]} FILE 01", "word": "BRIEF"}),
        "readMinutes": data.get("read_minutes", 7),
        "sources": pick_sources(pool, data.get("source_indices")),
        "factCheck": {"title": "사실 확인·출처", "note": "\n".join(fact)},
        "i18n": data.get("i18n", {}),
        "meta": {
            "generated_at": kst_now().isoformat(timespec="seconds"),
            "model": used_model,
            "source_pool": len(pool),
            "regenerated": len(notes) > 0,
            "notes": notes,
            "below_target": bool(final_problems),
        },
    }
    return out


def webzine_html(article: dict) -> str:
    i18n_rows = "".join(
        f"<tr><th>{lang.upper()}</th><td><strong>{v.get('title','')}</strong><br>{v.get('deck','')}<br>"
        f"<small>{', '.join(v.get('tags', []))}</small></td></tr>"
        for lang, v in (article.get("i18n") or {}).items()
    )
    sources = "".join(f'<li><a href="{s["url"]}">{s["name"]}</a></li>' for s in article.get("sources", []))
    return f"""<!DOCTYPE html>
<html lang="ko"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{article['title']} — 인사이트 브리프 초안</title>
<style>
 body{{font-family:-apple-system,'Apple SD Gothic Neo','Malgun Gothic',sans-serif;max-width:760px;margin:0 auto;padding:24px;line-height:1.75;color:#1a1a1a;background:#fff}}
 .kicker{{font-size:12px;letter-spacing:.12em;color:#b45309;font-weight:700}}
 h1{{font-size:28px;line-height:1.35;margin:10px 0}}
 .deck{{font-size:17px;color:#333;font-weight:600}}
 .meta{{font-size:12px;color:#777;margin:14px 0 24px;border-bottom:1px solid #eee;padding-bottom:14px}}
 .summary{{background:#f8f9fa;padding:16px 20px;border-radius:8px;font-size:15px}}
 h2{{font-size:20px;margin-top:32px}} h3{{font-size:17px}}
 blockquote{{border-left:3px solid #ddd;margin:20px 0;padding:4px 16px;color:#444}}
 table{{border-collapse:collapse;width:100%;font-size:13px;margin:24px 0}}
 th,td{{border:1px solid #e5e5e5;padding:8px;text-align:left;vertical-align:top}} th{{background:#fafafa;width:64px}}
 .src{{font-size:12px;color:#666}} .badge{{display:inline-block;background:#fff7ed;color:#9a3412;font-size:11px;padding:2px 8px;border-radius:10px;margin-right:4px}}
</style></head><body>
<div class="kicker">인사이트 브리프 · {article['section']} · 초안(DRAFT)</div>
<h1>{article['title']}</h1>
<p class="deck">{article['deck']}</p>
<div class="meta">{article['date']} · {article['author']} {article['authorRole']} · 읽기 {article['readMinutes']}분 ·
 {''.join(f'<span class="badge">#{t}</span>' for t in article['tags'][:8])}</div>
<div class="summary"><strong>요약</strong><ul>{''.join(f'<li>{s}</li>' for s in article['summary'])}</ul></div>
<div class="body">{md_to_html(article['body_markdown'])}</div>
<h2>사실 확인·출처</h2>
<p class="src">{json_to_html(article['factCheck']['note'])}</p>
<ul class="src">{sources}</ul>
<h2>4개국어 메타</h2>
<table>{i18n_rows}</table>
</body></html>"""


def json_to_html(text: str) -> str:
    return "<br>".join(inline(line) for line in (text or "").split("\n"))


# ---------------------------------------------------------------- 블로그 초안

BLOGGER_PROMPT = """당신은 한국에서 블로그 6곳을 직접 운영하는 사람이다. 오늘 {date}, '{name}'({domain})에 올릴\n글 1편을 {language_label}로 쓴다. 초안이며 사람이 검토한 뒤 발행한다.\n\n[독자] {audience}\n[이 블로그의 분야] {field}\n[이 블로그만의 각도] {differentiate}\n[최근 이미 다룬 주제 — 같은 주제·같은 제목 금지]\n{recent}\n\n[근거 자료 — 이 목록 밖의 사실·수치·인용은 쓰지 않는다]\n{sources}\n\n[작성 규칙]{rules}\n- 분량: {length_rule}\n- H2 절을 6개 쓴다. **각 절은 문단 3~4개, 국문 420~520자(영문 220~280 words)**로 채운다.\n  (6절 × 450자 = 2,700자 / 6절 × 250 words = 1,500 words)\n- 첫 문장은 인사 없이 손해/이득·숫자·핵심 질문으로 시작한다.\n- H2 소제목 4~6개, 소제목 다음 첫 문장에 답을 먼저 쓴다.\n- 마지막에 독자가 오늘 할 수 있는 구체적 행동 1~2가지를 문단으로 맺는다(요약 목록 금지).\n- meta_description: 검색 설명 {meta_rule}\n- labels: 아래 후보 중 2~4개. {label_hint}\n- post_type: \"검색형\" 또는 \"홈판형\" 중 이 글 성격.\n- three_questions: 글을 쓰기 전 정한 독자 검색 질문 3개.\n- image_prompts: 본문에 넣을 실사 사진 1~2장의 영어 생성 프롬프트(텍스트·로고 없음, 구체적 장면).\n- fact_check: 자료로 확인한 수치·날짜와, 확인되지 않아 일반화한 부분을 각각 한 줄로.\n- internal_link_topic: 같은 블로그의 기존 글과 연결할 만한 주제 1개(URL은 사람이 채운다).\n- source_indices: 실제로 근거로 쓴 [S#] 번호 배열(최소 1개).\n\n[절대 금지 — 신상·회사 비노출]\n실제 개인 이름, 실제 회사명, 특정 동네·주소, 연락처, 특정 개인의 재무·건강 상태를 쓰지 않는다.\n경험담이 필요하면 '지난겨울 유럽에서', '한 중소 수입업체 담당자'처럼 익명·일반화한다.\n\n[출력] 아래 키만 가진 JSON 하나만 출력한다.\n{{\"title\": \"\", \"post_type\": \"\", \"meta_description\": \"\", \"labels\": [], \"body_markdown\": \"\",\n \"three_questions\": [\"\", \"\", \"\"], \"image_prompts\": [], \"internal_link_topic\": \"\",\n \"fact_check\": [], \"source_indices\": []}}"""


def generate_blogger(profile: dict, radar: list[dict], date: str, models: list[str]) -> dict:
    pool = build_source_pool(profile, radar)
    if not pool:
        raise RuntimeError(f"{profile['name']}: 근거 자료를 하나도 못 모았습니다.")
    recent = recent_topics(profile["id"]) or ["(최근 7일 초안 없음)"]
    is_en = profile["language"] == "en"
    length_rule = ("영문 1,400~1,700 words (본문 단어 수 1,400 이상 — 이보다 짧으면 반려된다)" if is_en
                   else "국문 공백 제외 2,400자 이상(공백 포함 약 2,900자, 본문 어절 800~1,000). "
                        "이보다 짧으면 반려된다.")
    prompt = BLOGGER_PROMPT.format(
        date=date, name=profile["name"], domain=profile["domain"],
        language_label="영어" if is_en else "한국어",
        audience=profile["audience"], field=profile["field"],
        differentiate=profile["differentiate"],
        recent="\n".join(f"- {t}" for t in recent),
        sources=format_sources(pool),
        rules=WRITING_RULES_EN if is_en else WRITING_RULES_KO,
        length_rule=length_rule,
        meta_rule="140~160 characters" if is_en else "120~150자",
        label_hint=", ".join(profile["labels"]),
    )
    notes: list[str] = []
    final_problems: list[str] = []
    data, used_model = None, ""
    best: tuple | None = None
    for attempt in range(3):
        if attempt == 0:
            p = prompt
        else:
            # 분량이 모자라면 전면 재작성보다 '기존 본문 유지 + 절 추가'가 잘 먹는다.
            prev = {k: data.get(k) for k in ("title", "meta_description", "labels", "body_markdown")}
            deficit = ""
            if is_en:
                cur = count_words(data.get("body_markdown", ""))
                if cur < 1400:
                    deficit = f"현재 {cur} words다. 최소 {1400 - cur + 150} words를 더 써서 1,550 words 이상으로 만들어라."
            else:
                cur = count_chars_no_space(data.get("body_markdown", ""))
                if cur < 2350:
                    deficit = f"현재 공백 제외 {cur}자다. 최소 {2400 - cur + 250}자를 더 써서 2,650자 이상으로 만들어라."
            p = (prompt
                 + "\n\n[직전 초안 — 이 내용을 유지하며 확장한다]\n"
                 + json.dumps(prev, ensure_ascii=False)[:16000]
                 + "\n\n[수정·확장 지시]\n- " + " ".join(final_problems)
                 + ("\n- " + deficit if deficit else "")
                 + "\n- 기존 문장·절은 삭제하거나 줄이지 않는다. 자료에 근거한 새 H2 절 2~3개를 본문 끝(마지막 행동 제안 앞)에 덧붙이고,"
                   " 기존 절에는 확인된 수치·날짜·사례 문장을 보강한다.\n- 같은 말을 반복해 분량을 채우면 안 된다."
                 "\n- 출력은 처음과 같은 키를 가진 JSON 전체(수정된 body_markdown 포함)다. 설명 문장은 넣지 않는다.")
        text, used_model = call_model(p, max_output_tokens=26000, model_chain=models, purpose="blog")
        try:
            data = extract_json(text)
        except Exception as exc:  # noqa: BLE001
            final_problems = [f"JSON 파싱 실패: {exc}"]
            notes.append("응답이 JSON이 아니었습니다. 설명 없이 JSON 객체 하나만 다시 출력하세요.")
            print(f"  · {profile['id']} JSON 파싱 실패 — 재시도", file=sys.stderr)
            continue
        if attempt > 0 and prev:
            for k, v in prev.items():        # 확장 응답이 일부 키를 빼먹으면 직전 값을 되쓴다
                if not data.get(k):
                    data[k] = v
        body = data.get("body_markdown", "")
        problems = []
        if is_en and count_words(body) < 1400:
            problems.append(f"Body is only {count_words(body)} words; it must reach 1,400.")
        if not is_en and count_chars_no_space(body) < 2350:
            problems.append(f"본문이 짧습니다(공백 제외 {count_chars_no_space(body)}자). 2,400자 이상이어야 합니다.")
        meta_desc = (data.get("meta_description") or "").strip()
        min_meta = 130 if is_en else 100
        if len(meta_desc) < min_meta:
            problems.append(f"meta_description 이 너무 짧습니다({len(meta_desc)}자). "
                            "영문 140~160자 / 국문 120~150자로 다시 쓰세요.")
        violations = find_violations(data)
        if violations:
            problems.append("다음 표현이 들어갔습니다: " + ", ".join(violations) +
                            " — 실제 인물·회사·지역·연락처를 모두 익명화해 다시 쓰세요.")
        final_problems = problems
        score = (len(violations), -len(body))
        if best is None or score < best[0]:
            best = (score, data, problems)
        if not problems:
            break
        notes.append(" ".join(problems))
        print(f"  · {profile['id']} 보강: {notes[-1][:140]}", file=sys.stderr)
    if data is None:
        raise RuntimeError(f"{profile['name']}: 생성 실패")
    if best is not None and best[1] is not data:
        data, final_problems = best[1], best[2]
    if final_problems:
        print(f"  ! {profile['id']}: 세 번 시도 후에도 기준 미달({final_problems[0][:60]}) — 초안은 기록하고 index에 표시",
              file=sys.stderr)

    body_md = data.get("body_markdown", "").strip()
    body_html = md_to_html(body_md)
    footer = COMMUNITY_LINKS_EN if is_en else COMMUNITY_LINKS_KO
    image_prompts = [p for p in (data.get("image_prompts") or []) if isinstance(p, str) and p.strip()]
    if not image_prompts:
        image_prompts = [f"Realistic editorial photo illustrating: {data.get('title', profile['name'])}. "
                         "Natural daylight, no text, no logos, no identifiable faces."]
    out = {
        "blog": profile["id"],
        "domain": profile["domain"],
        "name": profile["name"],
        "language": profile["language"],
        "date": date,
        "title": data.get("title", "").strip(),
        "post_type": data.get("post_type", ""),
        "meta_description": data.get("meta_description", "").strip(),
        "labels": data.get("labels", [])[:4],
        "body_markdown": body_md,
        "body_html": body_html,
        "footer_html": f'<p class="community">{footer}</p>',
        "stats": {"words": count_words(body_md), "chars_no_space": count_chars_no_space(body_md)},
        "three_questions": data.get("three_questions", []),
        "image_prompts": image_prompts,
        "internal_link_topic": data.get("internal_link_topic", ""),
        "fact_check": data.get("fact_check", []),
        "sources": pick_sources(pool, data.get("source_indices")),
        "meta": {
            "generated_at": kst_now().isoformat(timespec="seconds"),
            "model": used_model,
            "source_pool": len(pool),
            "regenerated": len(notes) > 0,
            "notes": notes,
            "below_target": bool(final_problems),
            "final_problems": final_problems,
        },
    }
    return out


def blogger_markdown(draft: dict) -> str:
    labels = ", ".join(draft["labels"])
    facts = "\n".join(f"- {f}" for f in draft.get("fact_check") or [])
    sources = "\n".join(f"- {s['name']} <{s['url']}>" for s in draft.get("sources") or [])
    prompts = "\n".join(f"- {p}" for p in draft.get("image_prompts") or [])
    questions = "\n".join(f"- {q}" for q in draft.get("three_questions") or [])
    return f"""---
blog: {draft['blog']}
blogspot: {draft['domain']}
date: {draft['date']}
title: "{draft['title']}"
post_type: {draft['post_type']}
meta_description: "{draft['meta_description']}"
labels: [{labels}]
words: {draft['stats']['words']}
chars_no_space: {draft['stats']['chars_no_space']}
model: {draft['meta']['model']}
---

# {draft['title']}

{draft['body_markdown']}

---

## 발행 전 점검 (사람이 확인)\n
### 검색 설명 (Blogger '검색 설명' 칸)\n{draft['meta_description']}\n
### 라벨\n{labels}\n
### 이 글이 답한 독자 질문 3개\n{questions}\n
### 이미지 프롬프트 (유료 제미나이 이미지 생성 등)\n{prompts}\n
### 내부 링크 후보\n- {draft['internal_link_topic'] or '(없음)'}\n\n### 사실 확인 메모\n{facts or '- (없음)'}\n\n### 출처\n{sources or '- (없음)'}\n
### 하단 고정 링크 (본문 맨 아래에 붙일 것)\n{draft['footer_html']}\n"""


# ---------------------------------------------------------------- 파일 쓰기

def write_json(path: Path, data) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")


def write_index(date: str, webzine: list[dict], blogger: list[dict], errors: list[dict], elapsed: float,
                radar_at: str) -> None:
    lines = [f"# {date} 초안 목차", "",
             f"- 생성: {kst_now().strftime('%Y-%m-%d %H:%M')} KST (소요 {elapsed:.0f}초)",
             f"- 레이더 기준: {radar_at or '없음'}",
             "- 이 폴더는 **초안**입니다. 발행 전 사람이 사실 확인·이미지·검색 설명을 점검합니다.", ""]
    lines.append("## 웹진 (인사이트 브리프) — 3분야\n")
    lines.append("| 분야 | 제목 | 공백 제외 자수 | 모델 | 파일 |")
    lines.append("|---|---|---|---|---|")
    for a in webzine:
        flag = " ⚠️분량미달" if a["meta"].get("below_target") else ""
        lines.append(f"| {a['section']} | {a['title']} | {count_chars_no_space(a['body_markdown'])}{flag} | "
                     f"{a['meta']['model']} | `webzine/{a['category']}.json` · `.html` |")
    lines.append("\n## 구글 블로그 — 6곳\n")
    lines.append("| 블로그 | 제목 | 분량 | 유형 | 파일 |")
    lines.append("|---|---|---|---|---|")
    for d in blogger:
        unit = f"{d['stats']['words']} words" if d['language'] == 'en' else f"{d['stats']['chars_no_space']}자"
        flag = " ⚠️분량미달" if d["meta"].get("below_target") else ""
        lines.append(f"| {d['name']} (`{d['domain']}`) | {d['title']} | {unit}{flag} | {d['post_type']} | `blogger/{d['blog']}.json` · `.md` |")
    if errors:
        lines.append("\n## 실패·확인 필요\n")
        for e in errors:
            lines.append(f"- **{e['item']}**: {e['error']}")
    (DRAFTS_DIR / date / "index.md").write_text("\n".join(lines) + "\n", encoding="utf-8")


# ---------------------------------------------------------------- main

def main() -> int:
    ap = argparse.ArgumentParser(description="일일 웹진·블로그 초안 생성")
    ap.add_argument("--date", default=os.environ.get("DRAFT_DATE") or kst_now().strftime("%Y-%m-%d"))
    ap.add_argument("--only", choices=["all", "webzine", "blogger"], default="all")
    ap.add_argument("--section", action="append", help="webzine 분야 id (economy, ai, trade)")
    ap.add_argument("--blog", action="append", help="blogger id")
    ap.add_argument("--workers", type=int, default=3)
    ap.add_argument("--model", default=os.environ.get("GEMINI_MODEL", "").strip() or None)
    args = ap.parse_args()

    started = time.time()
    date = args.date
    models = ([args.model] + [m for m in MODEL_CHAIN if m != args.model]) if args.model else list(MODEL_CHAIN)

    if not (os.environ.get("GEMINI_API_KEY", "").strip() or os.environ.get("GROQ_API_KEY", "").strip()
            or os.environ.get("OPENROUTER_API_KEY", "").strip()):
        print("GEMINI_API_KEY / GROQ_API_KEY / OPENROUTER_API_KEY 가 모두 없습니다. 저장소 Secrets 를 확인하세요.",
              file=sys.stderr)
        return 2

    radar, radar_at = load_radar()
    print(f"레이더: {len(radar)}건 (기준 {radar_at or '없음'})")

    sections = [s for s in WEBZINE_SECTIONS if not args.section or s["id"] in args.section]
    profiles = [p for p in BLOG_PROFILES if not args.blog or p["id"] in args.blog]
    if args.only == "webzine":
        profiles = []
    elif args.only == "blogger":
        sections = []

    webzine_out, blogger_out, errors = [], [], []

    def run_webzine(sec):
        try:
            art = generate_webzine(sec, radar, date, models)
            write_json(DRAFTS_DIR / date / "webzine" / f"{sec['id']}.json", art)
            (DRAFTS_DIR / date / "webzine" / f"{sec['id']}.html").write_text(webzine_html(art), encoding="utf-8")
            print(f"  ✓ 웹진 {sec['label']}: {art['title']}")
            return art
        except Exception as exc:  # noqa: BLE001
            errors.append({"type": "webzine", "item": sec["label"], "error": str(exc)[:400]})
            print(f"  ✗ 웹진 {sec['label']}: {exc}", file=sys.stderr)
            return None

    def run_blogger(prof):
        try:
            draft = generate_blogger(prof, radar, date, models)
            write_json(DRAFTS_DIR / date / "blogger" / f"{prof['id']}.json", draft)
            (DRAFTS_DIR / date / "blogger" / f"{prof['id']}.md").write_text(blogger_markdown(draft), encoding="utf-8")
            print(f"  ✓ 블로그 {prof['id']}: {draft['title']} ({draft['stats']['words']}w)")
            return draft
        except Exception as exc:  # noqa: BLE001
            errors.append({"type": "blogger", "item": prof["id"], "error": str(exc)[:400]})
            print(f"  ✗ 블로그 {prof['id']}: {exc}", file=sys.stderr)
            return None

    with ThreadPoolExecutor(max_workers=max(1, args.workers)) as pool:
        futures = [pool.submit(run_webzine, s) for s in sections]
        futures += [pool.submit(run_blogger, p) for p in profiles]
        results = [f.result() for f in futures]
    webzine_out = [r for r in results if r and "category" in r]
    blogger_out = [r for r in results if r and "blog" in r]

    elapsed = time.time() - started
    DRAFTS_DIR.joinpath(date).mkdir(parents=True, exist_ok=True)
    write_json(DRAFTS_DIR / date / "run-meta.json", {
        "date": date,
        "generated_at": kst_now().isoformat(timespec="seconds"),
        "elapsed_seconds": round(elapsed, 1),
        "radar_generated_at": radar_at,
        "radar_items": len(radar),
        "models": models,
        "webzine": [w["id"] for w in webzine_out],
        "blogger": [b["blog"] for b in blogger_out],
        "errors": errors,
    })
    write_index(date, webzine_out, blogger_out, errors, elapsed, radar_at)

    print(f"\n완료: 웹진 {len(webzine_out)}/{len(sections)}편 · 블로그 {len(blogger_out)}/{len(profiles)}편 "
          f"· 실패 {len(errors)}건 · {elapsed:.0f}초")
    print(f"경로: {DRAFTS_DIR / date}")
    return 1 if errors else 0


if __name__ == "__main__":
    sys.exit(main())
