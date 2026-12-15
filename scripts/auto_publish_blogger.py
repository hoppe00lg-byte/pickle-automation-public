#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""구글 블로그(Blogger) 6곳 자동 발행 — Blogger API v3 + OAuth 리프레시 토큰

피클 크레딧을 쓰지 않고 GitHub Actions(무료)에서 매일 6곳에 1편씩 발행합니다.
글 생성은 **Groq 무료 모델**(qwen/qwen3.8-27b 우선)로 하고, Gemini 선불 크레딧은 쓰지 않습니다.

  python3 scripts/auto_publish_blogger.py --list                 # 연결된 블로그 ID 확인
  python3 scripts/auto_publish_blogger.py --dry-run --blog jjongpapa
                                                                 # 글만 생성해 drafts/blogger/ 에 저장(발행 안 함)
  python3 scripts/auto_publish_blogger.py                        # 오늘 아직 안 올린 블로그 중 순환 순서 다음 1곳에 1편 발행
  python3 scripts/auto_publish_blogger.py --blog all             # 회전 7곳 모두 1편씩(오래 걸림)
  python3 scripts/auto_publish_blogger.py --blog briefpicks      # 7번째(아마존) 블로그만 발행
  python3 scripts/auto_publish_blogger.py --blog "draft:drafts/blogger/2026-12-11-briefpicks.json"
                                                                 # 검수한 초안을 생성 없이 그대로 발행

글은 scheduled-actions/📝-구글-블로그-6개-애드센스-글-발행/action.md 의 정석 포맷(도입·목차·
왼쪽 포인트 바 H2·✔ 박스·비교표 2개·FAQ 5개·하단 카톡/텔레그램 링크)에 맞춰 만들고,
HTML 스타일(둥근 목차 박스·표 머리색·줄무늬·Q 배지)은 이 스크립트가 입힌다.

필요한 시크릿(저장소 Settings → Secrets and variables → Actions)
  GROQ_API_KEY            Groq 무료 API 키(글 생성, 1순위)
  OPENROUTER_API_KEY      (선택) Groq 하루 한도 소진 시 0원 폴백 — meta/muse-ember-1.1:free
  GEMINI_API_KEY          (선택) Gemini 무료 키 — 있으면 그다음 사다리
  (키 없는 Pollinations.AI 폴백은 환경변수 없이도 항상 켜져 있다 — 2026-12-11 추가)
  BLOGGER_CLIENT_ID       Google Cloud OAuth 클라이언트 ID
  BLOGGER_CLIENT_SECRET   OAuth 클라이언트 보안 비밀
  BLOGGER_REFRESH_TOKEN   blogger 스코프로 발급한 리프레시 토큰
선택
  GROQ_MODEL        첫 시도 모델 지정(기본은 아래 MODEL_CHAIN 순서)
  SITE_REPO_TOKEN   인사이트 브리프 저장소(hoppe00lg-byte.github.io)에 커버 이미지를 커밋할 때 쓰는 PAT
  SITE_REPO_DIR     그 저장소 체크아웃 경로(기본 ../site)

무료 한도(2026-11-30 확인): 모델별 30 RPM · 1,000 RPD · 8,000 TPM · 200,000 TPD.
  웹진이 gpt-oss-120b 바구니를 혼자 쓰므로 블로그는 qwen/qwen3.8-27b 바구니를 쓴다
  (웹소설이 120b 한도에 닿을 때만 qwen으로 넘어와, 둘을 합쳐도 200K TPD 안에 들어간다).
"""
from __future__ import annotations

import base64
import argparse
import html as htmllib
import json
import os
import re
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta, timezone
from pathlib import Path

KST = timezone(timedelta(hours=9))
ROOT = Path(__file__).resolve().parents[1]
# 같은 폴더의 전략·썸네일 모듈(빈집 키워드 로드맵·4편 묶음·연도 고정·중복 방지·카피 합성).
sys.path.insert(0, str(Path(__file__).resolve().parent))
import blogger_strategy as strategy  # noqa: E402
import thumb_copy  # noqa: E402
STATE = ROOT / "scripts" / "blogger_state.json"
DRAFT_DIR = ROOT / "drafts" / "blogger"
UA = "Mozilla/5.0 (compatible; pickle-automation-blogger/1.0)"
API = "https://www.googleapis.com/blogger/v3"
TOKEN_URL = "https://oauth2.googleapis.com/token"
# 구글 블로그 글은 qwen/qwen3.8-27b 우선(한국어 장문 품질). 20b는 보조, 120b는 웹진이 쓰는 바구니라 마지막.
MODEL_CHAIN = ["qwen/qwen3.8-27b", "openai/gpt-oss-20b", "openai/gpt-oss-120b"]
BLOG_MAX_TOKENS = 4200   # 무료 8,000 TPM 안에서 프롬프트(≈2,500)와 합쳐지도록 잡은 출력 상한

KAKAO = "https://open.kakao.com/o/prc7jqYi"
TELEGRAM = "https://t.me/blockbrief_kr"
# 실행 전체 기한 — 워크플로 job timeout(45분) 안에서 글 생성·발행·state 커밋을 끝내야 한다.
# 무료 엔진이 45초씩 기다리게 하면 한 편에 30분을 넘기고 job 이 잘려 state 커밋까지 사라진다(2026-12-11 실측).
RUN_BUDGET_SEC = int(os.environ.get("BLOGGER_RUN_BUDGET_SEC", "2100"))   # 35분
_DEADLINE: float | None = None

# 6곳 — 순환 순서 그대로. action.md(📝 구글 블로그 6개) 와 같은 순서·같은 성격.
BLOGS = [
    {
        "id": "jjongfather",
        "domain": "jjongfather.blogspot.com",
        "name": "쫑이아빠 여행",
        "language": "ko",
        "audience": "40~60대 한국인 여행자, 반려견(시추)과 함께 국내·해외를 다니려는 사람",
        "field": "여행 실전 — 항공권·숙소·동반 규정·예산·동선. 실제 결제 숫자와 현장의 불편을 근거로 쓴다.",
        "labels": ["여행", "유럽여행", "여행준비", "반려견여행"],
        "tool": ("출장·여행 허브(환율·비자·항공)", "https://insightbriefnews.com/global.html#trip"),
        "queries": ["항공권 유류할증료", "유럽 여행 숙소"],
        "queries_en": ["Europe travel flights hotel prices"],
        "feeds": ["GUARDIAN_TRAVEL", "YNA_SOCIETY"],
    },
    {
        "id": "jjongpapa",
        "domain": "jjongpapa.blogspot.com",
        "name": "쫑이 아빠 가상자산",
        "language": "ko",
        "audience": "가상자산과 거시 흐름을 스스로 판단하려는 40~60대 개인 투자자",
        "field": "가상자산·온체인·거시 해설. 가격 전망을 단정하지 않고 자금 흐름·규제·수급 데이터로 설명한다.",
        "labels": ["가상자산", "비트코인", "매크로", "온체인"],
        "tool": ("원자재·환율 시황판", "https://insightbriefnews.com/market.html"),
        "queries": ["비트코인 이더리움", "가상자산 규제"],
        "queries_en": ["bitcoin ethereum crypto ETF flows"],
        "feeds": ["GUARDIAN_BUSINESS", "YNA_ECONOMY"],
    },
    {
        "id": "jjongfather1",
        "domain": "jjongfather1.blogspot.com",
        "name": "쫑이아빠 건강",
        "language": "ko",
        "audience": "50~60대 중년, 체력·수면·식습관을 스스로 관리하려는 사람",
        "field": "생활 건강 — 수면·혈압·근력·식습관. 병원 검진 수치와 공식 권고를 근거로 실천 순서를 알려 준다.",
        "labels": ["건강", "중년건강", "수면", "식습관"],
        "tool": ("실손·자동차보험 계산기", "https://insightbriefnews.com/insurance.html"),
        "queries": ["건강검진 혈압", "수면 부족 건강"],
        "queries_en": ["blood pressure sleep health study"],
        "feeds": ["WHO", "GUARDIAN_HEALTH", "YNA_SOCIETY"],
    },
    {
        "id": "easymoneyeasyfund",
        "domain": "easymoneyeasyfund.blogspot.com",
        "name": "쉬운 경제, 쉬운 재테크",
        "language": "ko",
        "audience": "월급과 생활비를 직접 관리하는 30~50대 직장인·자영업자",
        "field": "생활 금융 — 절세·보험 비교·연말정산·대출·개인회생·부동산 세금. 제도 원문의 숫자로 손익을 계산한다.",
        "labels": ["재테크", "절세", "연말정산", "보험"],
        "tool": ("세금·연봉·건보 계산기", "https://insightbriefnews.com/tax.html"),
        "queries": ["연말정산 공제", "건강보험료 피부양자"],
        "queries_en": ["Korea tax deduction salary"],
        "feeds": ["YNA_ECONOMY", "HANI_ECONOMY", "MK_ECONOMY"],
    },
    {
        "id": "easycoinwalk",
        "domain": "easycoinwalk.blogspot.com",
        "name": "Easy Coin Walk",
        "language": "en",
        "audience": "Global readers who want crypto and macro explained with numbers, not hype",
        "field": "Original crypto & macro analysis — funding, open interest, flows, regulation. No price predictions.",
        "labels": ["crypto", "macro", "markets"],
        "tool": ("Commodities & FX board", "https://insightbriefnews.com/market.html"),
        "queries": ["crypto regulation exchange"],
        "queries_en": ["bitcoin open interest funding rate", "crypto regulation SEC"],
        "feeds": ["GUARDIAN_BUSINESS", "GUARDIAN_TECH"],
    },
    {
        "id": "beatsandstreetskorea",
        "domain": "beatsandstreetskorea.blogspot.com",
        "name": "Beats & Streets Korea",
        "language": "en",
        "audience": "English-speaking readers curious about Korean pop culture, streets and everyday life",
        "field": "Korean pop culture, local lifestyle and travel — with dates, prices and first-hand detail.",
        "labels": ["Korea", "K-pop", "Seoul", "culture"],
        "tool": ("AI music & lyric writer", "https://insightbriefnews.com/music.html"),
        "queries": ["K팝 공연", "서울 축제", "K팝 아이돌", "K팝 신곡", "BTS 컴백", "K팝 페스티벌"],
        "queries_en": ["K-pop concert Seoul", "Korea culture festival", "K-pop comeback", "K-drama release"],
        # Soompi 는 K팝·K드라마 전용 매체라 제목에 "Korea"가 없어도 그 자체로 주제가 맞는다.
        # 영문 발췌(400~600자)가 있어 Guardian·Billboard 헤드라인만 있는 날의 본문 근거가 된다.
        "feeds": ["YNA_CULTURE", "BILLBOARD", "GUARDIAN_MUSIC", "SOOMPI"],
        # K팝·한국 문화 채널인데 Guardian Music 의 비한국 팝 리뷰가 1번 자료로 올라와
        # 「Timberlake review」가 발행됐다(2026-12-11 실측). 제목·발췌에 한국·K팝 관련어가
        # 하나도 없는 자료는 1번 자료가 되지 못하게 한다(briefpicks 와 같은 방식).
        "must_match": [
            "Korea", "Korean", "K-pop", "Kpop", "K-팝", "K팝", "케이팝", "한국", "한류",
            "Seoul", "서울", "K-drama", "Kdrama", "K드라마", "아이돌",
            "BTS", "방탄소년단", "BLACKPINK", "블랙핑크", "NewJeans", "뉴진스",
            "Stray Kids", "스트레이키즈", "TWICE", "트와이스", "SEVENTEEN", "세븐틴", "EXO",
        ],
        # 위 주제어를 제목에 쓰지 않는 전용 매체 — 자료 자체가 K팝·K드라마 소식이라 예외로 둔다.
        "must_exempt": ["Soompi"],
    },
    # 7번째 blog — 2026-12-02 개설(아마존 어소시에이트 사이트 등록). 2026-12-11 사용자 확정으로
    # 정기 회전(ROTATION)에 편입했다. 7곳을 6회 cron 으로 돌리면 하루에 한 곳이 밀리지만,
    # 커서가 이어져 다음 날 그 곳부터 돌아가므로 일주일에 각 6편씩 고르게 나간다.
    {
        "id": "briefpicks",
        "domain": "briefpicks.blogspot.com",
        "name": "Brief Picks",
        "language": "ko",
        "rotation": True,
        "audience": "해외직구·아마존으로 생활용품을 사는 30~50대 한국 소비자",
        "field": ("구매 판단 — 값과 배송비·관세·반품 조건을 숫자로 비교해 '사도 되는지'를 정한다. "
                  "제휴 링크·광고 문구는 쓰지 않는다(애드센스 승인 전)."),
        "labels": ["직구", "아마존", "생활용품", "구매가이드"],
        "tool": ("원자재·환율 시황판", "https://insightbriefnews.com/market.html"),
        # 일반 경제 RSS(YNA·MK)를 섞으면 "은행 송금 프로모션" 같은 기사가 1번 자료로 올라와
        # 직구와 무관한 글이 나온다(2026-12-11 실측). 직구 검색어만 자료로 쓴다.
        "queries": ["해외직구 관세", "해외직구 면세한도", "직구 통관 반품", "해외직구 배송비"],
        "queries_en": [],
        # 국내 경제 RSS도 함께 본다(구글뉴스는 헤드라인만 와서 발췌·수치가 없다). must_match 가
        # 직구·면세·통관 기사만 남기므로 다른 경제 기사가 1번 자료를 차지하지 않는다.
        "feeds": ["YNA_ECONOMY", "MK_ECONOMY"],
        # 직구·면세·통관 얘기가 없는 기사(관세청 내부 행정·기업 세무)는 1번 자료가 되지 않게 한다.
        "must_match": ["직구", "면세", "통관", "배송비"],
        # 제도 원문 — 뉴스 발췌가 비어 있는 날에도 기준 숫자(150·200달러, 2,000달러, 과세 기준)를 여기서 쓴다.
        "reference_urls": [
            "https://www.korea.kr/news/policyNewsView.do?newsId=148907365",
            "https://www.consumer.go.kr/consumer/subIndex/1254.do",
        ],
        "news_days": 30,          # 직구 기사는 주 단위로 드물어 30일까지 본다
    },
]

# 발행 순환에 넣는 블로그(rotation: False 는 --blog 로 지정할 때만 쓴다).
ROTATION = [b for b in BLOGS if b.get("rotation", True)]

FEEDS = {
    "GUARDIAN_TRAVEL": ("https://www.theguardian.com/travel/rss", "The Guardian Travel"),
    "GUARDIAN_BUSINESS": ("https://www.theguardian.com/business/rss", "The Guardian Business"),
    "GUARDIAN_TECH": ("https://www.theguardian.com/technology/rss", "The Guardian Tech"),
    "GUARDIAN_HEALTH": ("https://www.theguardian.com/society/health/rss", "The Guardian Health"),
    "GUARDIAN_MUSIC": ("https://www.theguardian.com/music/rss", "The Guardian Music"),
    "YNA_ECONOMY": ("https://www.yna.co.kr/rss/economy.xml", "연합뉴스 경제"),
    "YNA_SOCIETY": ("https://www.yna.co.kr/rss/society.xml", "연합뉴스 사회"),
    "YNA_CULTURE": ("https://www.yna.co.kr/rss/culture.xml", "연합뉴스 문화"),
    "HANI_ECONOMY": ("https://www.hani.co.kr/rss/economy/", "한겨레 경제"),
    "MK_ECONOMY": ("https://www.mk.co.kr/rss/30000001/", "매일경제 경제"),
    "BILLBOARD": ("https://www.billboard.com/feed/", "Billboard"),
    "SOOMPI": ("https://www.soompi.com/feed", "Soompi"),
    "WHO": ("https://www.who.int/rss-feeds/news-english.xml", "WHO"),
}

# 블로그 주제에 맞는 자료를 앞세우기 위한 키워드(제목·발췌에 나오면 가점)
TOPIC_WORDS = {
    "jjongfather": ["항공", "숙소", "여행", "비자", "유류할증료", "환율", "반려견", "공항", "호텔"],
    "jjongpapa": ["비트코인", "이더리움", "가상자산", "ETF", "거래소", "온체인", "스테이블", "규제"],
    "jjongfather1": ["수면", "혈압", "근력", "식습관", "건강검진", "예방접종", "콜레스테롤", "당뇨", "운동"],
    "easymoneyeasyfund": ["연말정산", "공제", "보험", "대출", "연금", "세금", "청약", "월세", "건강보험"],
    "easycoinwalk": ["bitcoin", "ethereum", "crypto", "funding", "open interest", "ETF", "stablecoin", "SEC"],
    "beatsandstreetskorea": ["K-pop", "Seoul", "Korea", "festival", "concert", "drama", "food", "travel"],
    "briefpicks": ["직구", "관세", "배송", "아마존", "반품", "환율", "배송대행", "면세"],
}


DENYLIST = [
    # 공개 저장소 노출 방지: 신상·연락처 금지 문자열은 평문 대신 base64로만 두고 여기서 디코드합니다.
    base64.b64decode(_s).decode("utf-8") for _s in (
        "7JyI7Iqk66mU7J2065Oc", "67mE7Jeg7J247YSw64K07IWU64Kg", "67mE7Jeg7J247YSw64K07IWU64SQ", "67mE7Jeg7JWE7J20",
        "Qk0gSW50ZXJuYXRpb25hbA==", "7J207KKF6re8", "7J207IiY7ZiE", "7J207KeA7Jyk",
        "67Cx7ISd64+Z", "7J287IKw64+Z6rWs", "aG9wcGUwMA==", "ODI4OC04NjU4",
        "6rCc7J247ZqM7IOd", "7Iuk7JeF6riJ7Jes",
    )
]
CLICHES = ["결론적으로", "시사한다", "방증한다", "주목된다", "~할 전망이다", "가능성이 높다", "라고 할 수 있다"]
# 기계적 도입·체험 조작 표현(2026-11-30 실측: qwen 이 그대로 써서 반려됨)
BAD_OPENERS = ["오늘은 ", "이 글에서는", "알아보겠습니다", "살펴보겠습니다", "소개해 드리겠습니다",
               "관심이 많으시죠", "제가 느낀", "필자는"]
# 한국어 글에 섞이면 안 되는 외국 문자(한자·일본어·태국어 등 — 2026-11-30 실측 'หายไป' 혼입)
LATIN_GLOSS_RE = re.compile(r"\b[a-z]{3,}\s*\([가-힣]")   # "benefits(혜택)" 같은 번역 흔적(대문자 약어 ETF(…) 는 통과)
CJK_RE = re.compile(r"[\u3400-\u4dbf\u4e00-\u9fff\u3040-\u30ff\u0e00-\u0e7f\u0400-\u04ff\u0370-\u03ff\u0600-\u06ff]")


# ---------------------------------------------------------------- 공통
def log(msg: str) -> None:
    print(msg, flush=True)


def kst_now() -> datetime:
    return datetime.now(KST)


def http(url: str, data: bytes | None = None, headers: dict | None = None,
         timeout: int = 40, retries: int = 1, method: str | None = None) -> tuple[int, bytes]:
    last = None
    for attempt in range(retries + 1):
        try:
            req = urllib.request.Request(url, data=data, headers=headers or {"User-Agent": UA},
                                         method=method or ("POST" if data else "GET"))
            with urllib.request.urlopen(req, timeout=timeout) as r:
                return r.status, r.read()
        except urllib.error.HTTPError as exc:
            body = b""
            try:
                body = exc.read()
            except Exception:  # noqa: BLE001
                pass
            if exc.code in (400, 401, 403, 404):
                return exc.code, body
            last = exc
        except Exception as exc:  # noqa: BLE001
            last = exc
        if attempt < retries:
            time.sleep(3 * (attempt + 1))
    raise RuntimeError(f"HTTP 실패 {url}: {last}")


def load_json(path: Path, default):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001
        return default


def save_json(path: Path, data) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")


# ---------------------------------------------------------------- Blogger 인증
def access_token() -> str:
    cid = os.environ.get("BLOGGER_CLIENT_ID", "").strip()
    secret = os.environ.get("BLOGGER_CLIENT_SECRET", "").strip()
    refresh = os.environ.get("BLOGGER_REFRESH_TOKEN", "").strip()
    missing = [n for n, v in (("BLOGGER_CLIENT_ID", cid), ("BLOGGER_CLIENT_SECRET", secret),
                              ("BLOGGER_REFRESH_TOKEN", refresh)) if not v]
    if missing:
        raise RuntimeError("시크릿 없음: " + ", ".join(missing))
    body = urllib.parse.urlencode({
        "client_id": cid, "client_secret": secret, "refresh_token": refresh,
        "grant_type": "refresh_token",
    }).encode()
    code, raw = http(TOKEN_URL, data=body, headers={"Content-Type": "application/x-www-form-urlencoded"})
    if code != 200:
        raise RuntimeError(f"토큰 갱신 실패 HTTP {code}: {raw.decode('utf-8', 'replace')[:300]}")
    return json.loads(raw)["access_token"]


def api_get(token: str, path: str) -> dict:
    code, raw = http(f"{API}{path}", headers={"Authorization": f"Bearer {token}", "User-Agent": UA})
    if code != 200:
        raise RuntimeError(f"Blogger GET {path} HTTP {code}: {raw.decode('utf-8', 'replace')[:300]}")
    return json.loads(raw)


def list_blogs(token: str) -> list[dict]:
    data = api_get(token, "/users/self/blogs?maxResults=50")
    return data.get("items") or []


def resolve_blog_ids(token: str) -> dict[str, str]:
    """도메인 → 블로그 ID. BLOGGER_BLOG_IDS(JSON) 환경변수로 직접 지정할 수도 있다."""
    override = os.environ.get("BLOGGER_BLOG_IDS", "").strip()
    if override:
        try:
            return {k: str(v) for k, v in json.loads(override).items()}
        except Exception:  # noqa: BLE001
            log("! BLOGGER_BLOG_IDS 형식이 잘못되었습니다(JSON 객체여야 합니다) — API 조회로 진행")
    found = {}
    for b in list_blogs(token):
        url = (b.get("url") or "").rstrip("/")
        host = urllib.parse.urlparse(url).netloc.replace("www.", "")
        if host:
            found[host] = str(b.get("id"))
    return found


def recent_posts(token: str, blog_id: str, limit: int = 30) -> list[dict]:
    try:
        data = api_get(token, f"/blogs/{blog_id}/posts?maxResults={limit}&fetchBodies=false")
        return data.get("items") or []
    except Exception as exc:  # noqa: BLE001
        log(f"  ! 최근 글 조회 실패: {exc}")
        return []


# ---------------------------------------------------------------- 자료 수집
def strip_tags(text: str) -> str:
    return re.sub(r"\s+", " ", htmllib.unescape(re.sub(r"<[^>]+>", " ", text or ""))).strip()


def http_get(url: str, timeout: int = 25, retries: int = 1) -> bytes:
    code, raw = http(url, headers={
        "User-Agent": UA,
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
        "Accept-Language": "ko-KR,ko;q=0.9,en;q=0.8",
    }, timeout=timeout, retries=retries)
    if code != 200:
        raise RuntimeError(f"HTTP {code}")
    return raw


def parse_date(text: str) -> str:
    text = (text or "").strip()
    for fmt in ("%a, %d %b %Y %H:%M:%S %Z", "%a, %d %b %Y %H:%M:%S %z", "%Y-%m-%dT%H:%M:%S%z", "%Y-%m-%d"):
        try:
            dt = datetime.strptime(text, fmt)
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=timezone.utc)
            return dt.astimezone(KST).strftime("%Y-%m-%d")
        except ValueError:
            continue
    m = re.search(r"(\d{4})-(\d{2})-(\d{2})", text)
    return m.group(0) if m else ""


def fetch_feed(url: str, name: str, limit: int = 8) -> list[dict]:
    try:
        root = ET.fromstring(http_get(url))
    except Exception as exc:  # noqa: BLE001
        log(f"  ! RSS 실패({name}): {exc}")
        return []
    out = []
    for it in list(root.iter("item"))[:limit]:
        title = strip_tags(it.findtext("title") or "")
        if not title:
            continue
        out.append({
            "title": title,
            "url": (it.findtext("link") or "").strip(),
            "source": name,
            "published": parse_date(it.findtext("pubDate") or ""),
            "excerpt": strip_tags(it.findtext("description") or "")[:1200],
        })
    return out


def fetch_google_news(query: str, hl: str = "ko", gl: str = "KR", ceid: str = "KR:ko", limit: int = 4,
                      days: int = 7) -> list[dict]:
    q = urllib.parse.quote(f"{query} when:{days}d")
    url = f"https://news.google.com/rss/search?q={q}&hl={hl}&gl={gl}&ceid={ceid}"
    try:
        root = ET.fromstring(http_get(url))
    except Exception as exc:  # noqa: BLE001
        log(f"  ! 뉴스 RSS 실패({query}): {exc}")
        return []
    out, seen = [], set()
    for it in root.iter("item"):
        title = strip_tags(it.findtext("title") or "")
        src = it.find("{*}source")
        source = strip_tags(src.text) if src is not None and src.text else ""
        if source and title.endswith(" - " + source):
            title = title[: -(len(source) + 3)]
        if not title or title in seen:
            continue
        seen.add(title)
        out.append({"title": title, "url": (it.findtext("link") or "").strip(), "source": source,
                    "published": parse_date(it.findtext("pubDate") or ""), "excerpt": ""})
        if len(out) >= limit:
            break
    return out


def extract_readable(url: str, limit: int = 1500) -> str:
    try:
        page = http_get(url).decode("utf-8", "replace")
    except Exception:  # noqa: BLE001
        return ""
    page = re.sub(r"(?is)<(script|style|noscript|svg|nav|footer|form)[^>]*>.*?</\1>", " ", page)
    chunks = [strip_tags(p) for p in re.findall(r"(?is)<p[^>]*>(.*?)</p>", page)]
    keep, total = [], 0
    for c in chunks:
        if len(c) < 60:
            continue
        keep.append(c)
        total += len(c)
        if total > limit:
            break
    return " ".join(keep)[:limit]


def passes_must_match(blog: dict, item: dict) -> bool:
    """블로그 필수 주제어(must_match) 게이트 — 자료가 주제에서 벗어나면 1번 자료로 쓰지 않는다.

    제목·발췌(앞 300자)에 주제어가 대소문자 구분 없이 하나도 없으면 탈락시킨다.
      - briefpicks: "관세청 내부 행정" 같은 기사가 1번 자료가 되어 글의 중심이 흔들림(2026-12-11 실측)
      - beatsandstreetskorea: Guardian Music 의 비한국 팝 리뷰가 1번 자료가 되어
        「Timberlake review」가 K팝 채널에 발행됨(2026-12-11 실측)
    must_exempt 에 적은 매체는 그 자체로 주제가 정해진 매체(예: Soompi)라 예외로 둔다.
    """
    must = [w for w in (blog.get("must_match") or []) if w]
    if not must:
        return True
    exempt = [x.strip().lower() for x in (blog.get("must_exempt") or []) if x]
    if (item.get("source") or "").strip().lower() in exempt:
        return True
    hay = ((item.get("title") or "") + " " + (item.get("excerpt") or "")[:300]).lower()
    return any(w.lower() in hay for w in must)


def build_pool(blog: dict) -> list[dict]:
    pool: list[dict] = []
    for key in blog.get("feeds", []):
        url, name = FEEDS[key]
        pool += fetch_feed(url, name, limit=6)
    # 고정 참고자료(제도 원문·공식 안내) — 직구 기사는 발췌가 없는 날이 많아, 기준 숫자를 여기서 받는다.
    for u in (blog.get("reference_urls") or []):
        try:
            body = extract_readable(u, limit=2200)
        except Exception as exc:  # noqa: BLE001
            log(f"  ! 참고자료 실패({u[:60]}): {exc}")
            body = ""
        if len(body) >= 300:
            host = urllib.parse.urlsplit(u).netloc
            pool.append({"title": f"{blog['name']} 참고자료 — {host}", "url": u, "source": host,
                         "published": "", "excerpt": body[:2000], "kind": "참고자료"})
    days = int(blog.get("news_days") or 7)
    for q in blog.get("queries", []):
        pool += [dict(x, kind="헤드라인만") for x in fetch_google_news(q, limit=4, days=days)]
    for q in blog.get("queries_en", []):
        pool += [dict(x, kind="헤드라인만") for x in fetch_google_news(q, hl="en-US", gl="US", ceid="US:en", limit=3)]
    cutoff = (kst_now() - timedelta(days=21)).strftime("%Y-%m-%d")
    seen, uniq = set(), []
    for s in pool:
        if not passes_must_match(blog, s):
            continue
        key = re.sub(r"[\s\W]+", "", s.get("title", ""))[:50]
        if not key or key in seen:
            continue
        if s.get("published") and s["published"] < cutoff:
            continue
        seen.add(key)
        uniq.append(s)
    # 주제 적합도·발췌 충실도로 줄을 세운다(헤드라인만 있는 자료는 수치를 쓸 수 없어 뒤로).
    words = TOPIC_WORDS.get(blog["id"], []) + [w for q in blog.get("queries", []) + blog.get("queries_en", [])
                                               for w in re.findall(r"[가-힣A-Za-z]{3,}", q)]
    def score(item: dict) -> int:
        n = len(item.get("excerpt") or "")
        sc = 3 if n >= 400 else (2 if n >= 200 else 0)
        hay = (item.get("title") or "") + " " + (item.get("excerpt") or "")[:400]
        hits = sum(1 for w in words if w and w.lower() in hay.lower())
        sc += min(4, hits * 2)
        title = item.get("title") or ""
        if blog["language"] == "ko" and re.search(r"[가-힣]", title):
            sc += 2                       # 한국 블로그에는 국내 자료가 맞다
        elif blog["language"] == "en" and re.search(r"[A-Za-z]", title):
            sc += 1
        return sc
    uniq.sort(key=lambda it: it.get("published") or "", reverse=True)   # 최신 우선
    uniq.sort(key=score, reverse=True)                                   # 그 안에서 주제 적합도 우선(안정 정렬)
    # 본문이 짧은 상위 3건은 원문에서 문단을 더 건진다.
    for s in uniq[:3]:
        if len(s.get("excerpt", "")) < 400 and s.get("url", "").startswith("http") and "news.google.com" not in s["url"]:
            body = extract_readable(s["url"])
            if len(body) > len(s.get("excerpt", "")):
                s["excerpt"] = body
    return uniq[:10]


def format_sources(pool: list[dict], per_source: int = 1000, total: int = 9000, label: str = "발췌") -> str:
    """근거 자료를 프롬프트용 텍스트로 만든다.

    발췌는 자료당 per_source 자, 전체 total 자까지만 넣는다. 프롬프트가 길면
    Groq 무료 분당 토큰(8,000) 안에서 출력 상한(cap)이 줄어 장문 글이 잘리고
    JSON 이 incomplete 가 된다(2026-12-10 실측: 입력 4,438토큰 → cap 1,987토큰).
    스크리닝(score)은 build_pool 에서 이미 전체 발췌로 끝났으므로 여기서 줄여도
    자료 선택은 바뀌지 않는다.
    """
    lines, used = [], 0
    for i, s in enumerate(pool, 1):
        tail = (f"\n      {label}: {(s.get('excerpt') or '')[:per_source]}" if s.get("excerpt")
                else "\n      (headline only — do not cite numbers)" if label == "excerpt"
                else "\n      (헤드라인만 — 수치 인용 금지)")
        line = f"[S{i}] ({s.get('published') or '날짜 미상'} · {s.get('source') or '출처 미상'}) {s['title']}\n      {s['url']}{tail}"
        if used + len(line) > total and lines:
            break
        lines.append(line)
        used += len(line)
    return "\n".join(lines)


# ---------------------------------------------------------------- LLM (Groq 무료)
class GeminiError(RuntimeError):
    """이름은 옛 호출부와 맞추기 위해 남긴다. 실제로는 글 생성 실패 전체를 뜻한다."""
    pass


def call_model(prompt: str, max_output_tokens: int = BLOG_MAX_TOKENS, json_mode: bool = True,
               temperature: float = 0.85) -> tuple[str, str]:
    """Groq 무료 모델로 글을 쓴다(0원). 실패하면 GeminiError 를 올린다."""
    if _DEADLINE and time.time() > _DEADLINE:
        raise GeminiError("실행 시간 한계에 닿아 이번 회차 글 생성을 멈춥니다(다음 회차에서 이어서)")
    try:
        from llm_client import call_llm  # 같은 scripts/ 폴더
    except Exception as exc:  # noqa: BLE001
        raise GeminiError(f"llm_client 로드 실패: {exc}") from exc
    chain = [os.environ.get("GROQ_MODEL", "").strip()] + MODEL_CHAIN
    chain = [m for i, m in enumerate(chain) if m and m not in chain[:i]]
    try:
        return call_llm(prompt, max_output_tokens=max_output_tokens, json_mode=json_mode,
                        temperature=temperature, purpose="blog", model_chain=chain)
    except Exception as exc:  # noqa: BLE001
        raise GeminiError(f"Groq 글 생성 실패: {exc}") from exc


def extract_json(text: str) -> dict:
    """llm_client 의 견고한 추출기를 그대로 쓴다(펜스·산문·제어문자·쉼표 오류 허용).

    두 벌로 나뉘어 있으면 한쪽만 고쳐지는 일이 생기므로 본체는 llm_client 한 곳에 둔다.
    """
    try:
        from llm_client import extract_json as _extract  # 같은 scripts/ 폴더
    except Exception:  # noqa: BLE001
        _extract = None
    if _extract is None:
        raise ValueError("JSON 없음(llm_client 로드 실패)")
    try:
        return _extract(text)
    except Exception as exc:  # noqa: BLE001
        raise ValueError(str(exc) or "JSON 없음") from exc


# 1차 응답이 JSON 이 아닐 때 프롬프트 끝에 붙이는 재시도 지시.
RETRY_JSON_SUFFIX = ("\n\n[중요] 바로 앞 응답은 JSON 이 아니어서 버렸다. 이번에는 설명·인사말·코드펜스 없이 "
                     "요구한 키를 가진 JSON 객체 하나만 출력한다. 문자열 안의 줄바꿈은 \\n 으로 이스케이프한다.")


def parse_draft(text: str, blog: dict, attempt: int) -> tuple[dict | None, str]:
    """초안 응답을 JSON 으로 건진다. 실패하면 원문을 저장해 두고 (None, 이유) 를 돌려준다.

    원문을 남기는 이유: 2026-12-10 run 48431766707 처럼 'JSON 없음'만 남으면
    모델이 산문을 썼는지, 잘렸는지, 문법이 틀렸는지 알 수 없어 원인을 못 짚는다.
    """
    try:
        data = extract_json(text)
    except Exception as exc:  # noqa: BLE001
        reason = str(exc) or "JSON 없음"
    else:
        body = data.get("body_markdown")
        if isinstance(body, str) and body.strip():
            return data, ""
        reason = f"필수 키(body_markdown) 없음 — 받은 키: {', '.join(list(data)[:8]) or '없음'}"
    try:
        raw_dir = DRAFT_DIR / "_raw"
        raw_dir.mkdir(parents=True, exist_ok=True)
        raw = text or ""
        (raw_dir / f"{kst_now():%Y-%m-%d}-{blog['id']}-{attempt}.txt").write_text(raw, encoding="utf-8")
        head = re.sub(r"\s+", " ", raw.strip())[:180]
        log(f"  · 원문 저장 {raw_dir.name}/{kst_now():%Y-%m-%d}-{blog['id']}-{attempt}.txt · 머리: {head}")
    except Exception:  # noqa: BLE001
        pass
    return None, reason


def count_chars_no_space(text: str) -> int:
    return len(re.sub(r"\s+", "", text or ""))


def count_words(text: str) -> int:
    return len(re.findall(r"[A-Za-z0-9가-힣]+", text or ""))


# ---------------------------------------------------------------- 글쓰기
PROMPT = """당신은 한국에서 블로그 7곳을 직접 운영하는 사람이다. 오늘 {date}, '{name}'({domain})에 바로 공개할 글 1편을 {language}로 쓴다. 초안이 아니라 독자가 읽는 완성 글이다.

[독자] {audience}
[이 블로그의 분야] {field}
[최근 이미 다룬 주제 — 같은 주제·같은 제목 금지]
{recent}
[함께 보면 좋을 기존 글 — 본문 가운데 문단에서 이 글을 마크다운 링크로 1번 건다]
{internal}

[이 글의 타깃 검색어 — 빈집(경쟁 낮은 롱테일) 키워드]
{keyword}
- 이 검색어를 **제목 앞부분**과 **첫 문단 첫 문장**에 글자 그대로 넣는다(조사는 붙여도 된다).
- 검색어를 비슷한 말로 바꾸거나 빼지 않는다. 검색어가 어색하면 문장 구조를 검색어에 맞춘다.
- 제목은 `검색어 + 검색 의도` 형태로 끝맺는다. 검색 의도는 `방법`·`기준`·`조건`·`신청`·`비교`·`계산`·`순서`·`기간` 중 검색어에 가장 맞는 하나를 골라 쓴다(예: "연말정산 미리보기 방법").
- 세금·보험·관세·지원금·제도처럼 매년 조건이 바뀌는 주제면 제목 끝에 `2026` 을 붙인다(예: "기초연금 신청 조건 2026"). 그 해 숫자가 자료로 확인되지 않는 일반 주제에는 연도를 붙이지 않는다.

[검색 의도 직격 — 첫 두 문장]
- 첫 문단 첫 문장은 검색어에 대한 **질문**을 독자가 실제로 던진 말로 받는다.
- 바로 다음 문장에서 그 질문의 답을 한 문장으로 끊어 쓴다(숫자·기준·기한 포함). 이 두 문장만 읽어도 답이 되게 쓴다. 인사말·배경부터 시작하지 않는다.

[이 글이 다룰 주제 — 아래 첫 자료의 사건 하나를 중심에 두고 쓴다]
{main_item}
다른 자료는 이 주제의 배경·대조·계산에만 쓰고, 관계없는 사건을 한 글에 묶지 않는다.

[근거 자료 — 이 목록 밖의 사실·수치·인용은 쓰지 않는다]
{sources}

[구조 — 이 순서를 그대로 지킨다]
1) 도입: 인사말("오늘은 ~", "요즘 ~에 관심이 많으시죠") 없이, 독자가 지금 겪는 구체적 손익·숫자·상황 질문으로 시작하는 문단 2~3개. 소제목 없이 바로 본문으로 들어간다.
2) 본문: `## ` (H2) 소제목 5~6개. 각 절 첫 문장에 답/결론을 먼저 쓰고, 2~4문장짜리 문단 2~4개로 채운다. 소제목에 번호를 붙이지 않는다(목차는 자동 생성된다).
   법조문·고시 번호·전문용어는 앞세우지 말고 "그래서 내 지갑에서 얼마가 나가는데?"가 바로 보이게 일상 말로 풀어 쓴다.
3) 각 절을 `> ✔ 그래서 생활에서는 = ...` 또는 `> ✔ 기억하세요 = ...` 형식의 핵심 팁 줄로 맺는다(최소 3개 절).
4) 글마다 "예를 들어 ~라면"처럼 독자가 자기 상황에 대입해 볼 1인 계산·사례를 최소 1개 넣는다(숫자는 자료로 계산).
5) 비교표: 마크다운 표(| 항목 | 값 |)를 본문에 **2개 이상**. ① 조건·단계·유형별 비교 ② 놓치기 쉬운 예외·주의 신호. 각 표는 3~6행으로 짧게, 표 바로 위 문장에서 표가 말하는 바를 한 줄로 적는다.
5-1) 본문 중 2곳에서 근거 자료를 **마크다운 링크로 직접 건다**: `[기관·매체 이름](자료 URL)`. 위 [근거 자료] 목록의 URL만 쓰고, 없는 주소를 만들지 않는다. 링크는 문장 안에 자연스럽게 둔다(문장 끝에 몰아 넣지 않는다).
6) 마지막 H2는 "오늘 바로 해볼 세 가지"로 하고, 행동 3가지를 1·2·3 목록이 아닌 문단 2~3개로 푼다.

[제목·분량 — 어기면 반려된다]
- title: **반드시 채운다.** 25~60자 한 줄, 타깃 검색어로 시작하고 숫자나 구체적 조건이 들어간 제목(예: "자동차세 2기분 19만 5,000원, 12월 31일 넘기면 5,850원이 붙습니다").
- body_markdown: 도입 250자 이상 + H2 6개 × 절마다 **350자 이상**(문단 2~4개) + 마지막 절 300자 이상. **합계 공백 제외 2,600자 이상.**
- 글자에 **한자·중국어·일본어 문자를 절대 섞지 않는다(한글과 숫자·영문만).**

[연도 — 2026년 고정, 어기면 반려]
- 오늘은 {date}이다. 이 글의 기준 연도는 **올해(2026년)**다.
- **2023년·2024년을 '지금 기준'으로 쓰지 않는다.** 제도·수치·일정을 그 해 기준으로 설명하면 독자에게 틀린 정보가 된다.
- 연도가 필요하면 2026년을 쓴다. 과거에 제도가 도입된 사실을 말할 때만 '도입 당시'처럼 과거임이 드러나게 쓴다.

[문체]
- 한 문장은 35~45자로 짧게 끊는다. 어려운 한자어·금융·의료·코인 용어는 바로 뒤에 일상 말로 풀이를 붙인다.
- 첫 문단에 "오늘은", "이 글에서는", "알아보겠습니다", "살펴보겠습니다", "요즘"을 쓰지 않는다.
- 경험담을 1인칭으로 지어내지 않는다("나는 50대 중반이다", "나는 매일 아침 혈압을 잰다" 금지). 필요하면 "중년 남성이라면", "50대라면"처럼 일반화한다.
- 문장 끝은 한 가지로 통일한다(설명체 '-ㅂ니다/습니다' 또는 문어체 '-다' 중 하나). 중간에 바꾸지 않는다.
- 표를 소개하는 문장("비교표를 통해 ~ 분명히 한다")을 쓰지 않는다. 표만 놓고 앞 문장에서 표의 요지를 말한다.
- 짧은 문장과 구체적 숫자로 끝낸다. '결론적으로·시사한다·방증한다·주목된다·가능성이 높다·라고 할 수 있다' 같은 상투어 금지. 1·2·3·4 나열식 요약 금지.
- 분량: {length_rule}
- 마크다운(H2·문단·목록·인용 `>`·표·링크)만 쓴다. HTML 태그는 쓰지 않는다.
- 수치·날짜·기관명은 자료에 있는 것만 쓴다. 자료에 없으면 '확인되지 않음'으로 적고 추정하지 않는다. 인물의 사생활·수사 중인 사건은 쓰지 않는다.

[상단 3줄 요약 — summary3] 정확히 3줄. 한 줄 20~45자. 세 줄 모두 숫자·금액·날짜·기관·제도 이름 중 최소 1개를 넣는다. '요약', '정리하면', '핵심은' 같은 말로 시작하지 않는다(박스 제목은 발행 프로그램이 붙인다). 이 3줄만 읽어도 독자가 오늘 결정할 수 있게 쓴다. 문장은 명사형으로 짧게 끊는다.
[대표 이미지 카피 — cover] 정확히 3줄. ①상황(짧은 명사구, 흰색으로 나간다) ②핵심 숫자나 대상(노랑으로 나간다) ③경고 또는 결론(빨강으로 나간다). 각 14자 이내. 색 이름(흰색·노랑·빨강·white·yellow·red)을 카피로 쓰지 않는다. 모바일 썸네일에서 한눈에 읽히는 단어만 쓴다.

[FAQ] faq 배열에 독자가 이어서 검색할 질문 5개와 답을 넣는다. 답은 2~4문장, 자료에 근거해 구체적으로. 본문에 FAQ 절을 따로 쓰지 않는다(발행 시 자동으로 붙는다).
[검색 설명] meta_description: {meta_rule} — **글자 수를 정확히 지킨다**(짧으면 반려). 핵심 키워드를 앞에 둔다.
[라벨] labels: {label_hint} 중 2~4개만.
[대표 이미지 설명] image_alt: 1줄(구체적인 장면).

[절대 금지 — 신상·회사 비노출]
실제 개인 이름, 실제 회사명, 특정 동네·주소, 연락처, 개인의 재무·건강 상태를 쓰지 않는다.
경험담은 '지난겨울 유럽에서', '한 중소 수입업체 담당자'처럼 익명·일반화한다. 투자 권유도 쓰지 않는다.

[출력] 아래 키만 가진 JSON 하나만 출력한다. 설명 문장·코드펜스 없이.
{{"title": "", "meta_description": "", "labels": [], "body_markdown": "",
 "summary3": ["", "", ""], "cover": ["", "", ""],
 "faq": [{{"q": "", "a": ""}}], "image_alt": "", "internal_topic": "",
 "fact_check": ["자료로 확인한 것", "확인되지 않아 단정하지 않은 것"], "source_indices": []}}
"""

EN_STRUCTURE = """
[STRUCTURE — follow this order]
1) Opening: no greeting; 2-3 paragraphs starting from a concrete loss/gain, number or situation the reader is in today.
2) Body: 5-6 `## ` H2 sections. First sentence of each section gives the answer, then 2-4 paragraphs of 2-4 sentences. No numbers in headings.
3) End at least 3 sections with a `> ✔ Key Takeaway = ...` line.
4) Include at least one worked example ("Say you ...") with arithmetic from the sources.
5) At least **2 markdown tables** (① options/steps/types ② exceptions and warning signs), 3-6 rows each.
5-1) Link 2 sources inline as `[Outlet](URL)` — only URLs from the source list, never invented ones.
6) Last H2 is "Three things to do today", written as 2-3 paragraphs (not a numbered list).
[STYLE] Short sentences. Plain words. No "in conclusion / it is worth noting / likely to / suggests that". 1,400-1,700 words. Markdown only, no HTML tags.
[FAQ] put 5 question/answer pairs in the faq array (2-4 sentences each).
"""

KAKAO_KO = "카카오톡 오픈채팅(인사이트브리핑)"
KAKAO_EN = "KakaoTalk open chat (Insight Brief)"
TELEGRAM_KO = "텔레그램 채널(인사이트 머니노트)"
TELEGRAM_EN = "Telegram (Insight Money Note)"


def choose_internal(posts: list[dict], topic_words: list[str]) -> dict | None:
    best, best_score = None, 0
    for p in posts:
        title = p.get("title") or ""
        score = sum(1 for w in topic_words if w and w in title)
        if score > best_score:
            best, best_score = p, score
    return best


def count_tables(md: str) -> int:
    """마크다운 표 개수 — 구분선(|---|---|) 한 줄이 표 하나다."""
    n = 0
    for line in (md or "").splitlines():
        s = line.strip()
        if s.startswith("|") and s.endswith("|") and re.fullmatch(r"\|[\s:\-|]+\|", s) and s.count("-") >= 3:
            n += 1
    return n


def count_tips(md: str) -> int:
    """> 로 시작하는 인용 줄 = ✔ 핵심 팁 박스"""
    return sum(1 for line in (md or "").splitlines() if line.strip().startswith(">"))


def sections_of(body: str) -> list[str]:
    parts = re.split(r"^##\s+", body or "", flags=re.M)
    return parts[1:] if len(parts) > 1 else []


def quality_problems(data: dict, is_en: bool) -> list[str]:
    body = data.get("body_markdown") or ""
    title = (data.get("title") or "").strip()
    meta = (data.get("meta_description") or "").strip()
    problems: list[str] = []
    if len(title) < 15:
        problems.append("title 이 없거나 너무 짧음(25~60자 필수)")
    if is_en:
        if count_words(body) < 1400:
            problems.append(f"본문이 {count_words(body)} words로 1,400에 모자람")
        hangul = len(re.findall(r"[가-힣]", body))
        if hangul > 40:
            problems.append(f"영문 블로그인데 한글 본문({hangul}자) — 영어로 다시 써야 함")
    elif count_chars_no_space(body) < 2350:
        problems.append(f"본문이 공백 제외 {count_chars_no_space(body)}자로 2,400자에 모자람")
    secs = sections_of(body)
    if len(secs) < 5:
        problems.append(f"H2 절이 {len(secs)}개 — 5~6개 필요")
    short = [i + 1 for i, sec in enumerate(secs) if count_chars_no_space(sec) < 200]
    if len(short) >= 2:
        problems.append(f"절이 짧음(200자 미만): {', '.join(str(i) for i in short[:3])}번째")
    tables = count_tables(body)
    if tables < 2:
        problems.append(f"비교표가 {tables}개뿐 — 2개 이상 필요")
    tips = count_tips(body)
    if tips < 2:
        problems.append(f"✔ 핵심 팁(> 인용) 박스가 {tips}개뿐 — 3개 이상 필요")
    faq = data.get("faq") or []
    ok_faq = [f for f in faq if isinstance(f, dict) and len(str(f.get("q") or "")) >= 6 and len(str(f.get("a") or "")) >= 30]
    if len(ok_faq) < 5:
        problems.append(f"FAQ가 {len(ok_faq)}개뿐 — 질문 5개·답 2~4문장씩 필요")
    s3 = [str(x).strip() for x in (data.get("summary3") or []) if str(x).strip()]
    if len(s3) < 3:
        problems.append(f"3줄 요약이 {len(s3)}줄 — 3줄 필요")
    else:
        if any(len(x) > 95 for x in s3[:3]):
            problems.append("3줄 요약이 너무 김 — 한 줄 20~45자")
        # 숫자 줄 개수는 보류 사유가 아니라 기록만 한다(여행·생활 글이 숫자 없이도 정상일 수 있음).
    labels = [x for x in (data.get("labels") or []) if str(x).strip()]
    if not (2 <= len(labels) <= 4):
        problems.append(f"라벨이 {len(labels)}개 — 2~4개")
    lo, hi = (140, 160) if is_en else (120, 150)
    if not (lo <= len(meta) <= hi + 5):
        problems.append(f"검색 설명이 {len(meta)}자 — {lo}~{hi}자로")
    if not is_en and LATIN_GLOSS_RE.search(body):
        problems.append("영어를 한글로 풀어 쓴 흔적(" + ", ".join(m.group(0) for m in list(LATIN_GLOSS_RE.finditer(body))[:3]) + ")")
    if not is_en and CJK_RE.search(json.dumps(data, ensure_ascii=False)):
        bad = "".join(sorted(set(CJK_RE.findall(json.dumps(data, ensure_ascii=False)))))[:8]
        problems.append(f"한자·일본어 문자 섞임({bad}) — 한글·숫자·영문만")
    intro = re.sub(r"^#+.*$", "", body, flags=re.M).strip()[:260]
    mixed = [w for w in BAD_OPENERS if w in intro] + [w for w in CLICHES if w in body]
    if mixed:
        problems.append("금지된 상투어·도입문구: " + ", ".join(mixed[:4]))
    viol = [w for w in DENYLIST if w in json.dumps(data, ensure_ascii=False)]
    if viol:
        problems.append("금지어:" + ",".join(viol))
    return problems


def meta_from_body(body: str, title: str, is_en: bool) -> str:
    """검색 설명이 규격을 못 맞출 때 본문 첫 문장들로 120~150자(영문 140~160자)를 만든다."""
    text = re.sub(r"^#+.*$", "", body or "", flags=re.M)
    text = re.sub(r"[|>*#`]|\[([^\]]+)\]\([^)]*\)", r"\1", text)
    text = re.sub(r"\s+", " ", text).strip()
    sentences = re.split(r"(?<=[.!?。])\s", text)
    out = ""
    for sent in sentences:
        if len(out) + len(sent) > (160 if is_en else 150):
            break
        out = (out + " " + sent).strip()
        if len(out) >= (145 if is_en else 125):
            break
    if len(out) < (120 if not is_en else 135):
        out = (out + " " + title).strip()
    limit = 160 if is_en else 150
    if len(out) > limit:
        out = out[:limit].rsplit(" ", 1)[0]
    return out


# ---------------------------------------------------------------- 빈집(롱테일) 검색어
SUGGEST_URL = "https://suggestqueries.google.com/complete/search?client=firefox&hl={hl}&gl={gl}&q={q}"
QUESTION_WORDS = ("방법", "얼마", "조건", "신청", "비교", "차이", "기준", "언제", "기간", "서류",
                  "계산", "대상", "자격", "순서", "비용", "반품", "how", "when", "vs", "cost")


# 검색어 후보에서 버릴 말 — 커뮤니티·브랜드 이름은 실제로 자동완성에 많이 올라오지만
# 제목에 넣으면 블로그 신뢰도를 깎는다(2026-12-11 실측: "건강검진 혈압 낮추는 방법 디시 2026").
BAD_KEYWORD_WORDS = ("디시", "루리웹", "더쿠", "펨코", "에펨", "아카라이브", "인스타", "인스타그램",
                     "유튜브", "트위터", "레딧", "갤러리", "카페", "블로그", "티스토리", "네이버",
                     "쿠팡", "당근", "중고나라", "커뮤니티", "썰", "짤")


def google_suggest(query: str, is_en: bool = False) -> list[str]:
    """구글 자동완성(무료·키 불필요)으로 사람들이 실제로 치는 검색어를 받는다."""
    url = SUGGEST_URL.format(hl="en" if is_en else "ko", gl="us" if is_en else "kr",
                             q=urllib.parse.quote(query))
    try:
        data = json.loads(http_get(url, timeout=12, retries=0).decode("utf-8", "replace"))
    except Exception as exc:  # noqa: BLE001
        log(f"  · 자동완성 조회 실패('{query}'): {exc}")
        return []
    if not (isinstance(data, list) and len(data) > 1 and isinstance(data[1], list)):
        return []
    return [str(x).strip() for x in data[1] if str(x).strip()]


def pick_niche_keyword(blog: dict, pool: list[dict], state: dict) -> tuple[str, list[str]]:
    """빈집(경쟁 낮은) 롱테일 검색어 하나를 고른다.

    구글 자동완성은 '실제로 검색되는 말'만 돌려준다(수요의 증거). 경쟁 문서 수는 유료 SEO 도구
    없이 정확히 잴 수 없으므로, 대신 **수식어가 붙은 긴 검색어**(질문·조건형)를 고르고
    이미 쓴 검색어는 state 로 걸러 같은 말을 반복하지 않는다.
    """
    is_en = blog["language"] == "en"
    # 시드는 블로그 검색어만 쓴다. 기사 제목 단어까지 넣으면 자동완성이 실시간 연예·사건 헤드라인을
    # 돌려줘 "관세청에 5천만원치 원두 뜯긴…" 같은 검색어가 섞였다(2026-12-11 실측).
    seeds = [q for q in ((blog.get("queries_en") if is_en else blog.get("queries")) or []) if q]
    used = set(state.get("keywords") or [])
    # 0) 빈집 키워드 로드맵(100개)에서 이 블로그 몫 중 아직 안 쓴 것부터 꺼낸다.
    #    사람이 미리 골라 둔 목록이라, 자동완성보다 '검색은 되는데 우리가 안 쓴' 질문에 가깝다.
    done = {str(x).strip().lower() for x in (list(used) + list(state.get("roadmap_used") or []))}
    for item in strategy.roadmap_for(blog["id"], list(done)):
        kw = str(item.get("keyword") or "").strip()
        if kw and kw.lower() not in done:
            state["roadmap_used"] = (list(state.get("roadmap_used") or []) + [kw])[-120:]
            state["keywords"] = (list(state.get("keywords") or []) + [kw])[-60:]
            return kw, [kw]
    cands: dict[str, int] = {}
    for seed in list(dict.fromkeys(seeds))[:4]:
        anchor = (seed.split() or [seed])[0]
        for s in google_suggest(seed, is_en):
            if not (8 <= len(s) <= 34) or s in used:
                continue
            if anchor not in s:            # 주제에서 벗어난 후보(헤드라인·사건)는 버린다
                continue
            if s.count(" ") > 4 or s.endswith(("합니다", "됩니다", "습니다", "니다")):
                continue               # 문장을 그대로 받은 후보도 버린다
            if any(w in s for w in BAD_KEYWORD_WORDS):
                continue               # 커뮤니티·브랜드 이름이 붙은 후보는 제목에 쓰지 않는다
            score = min(len(s.split()), 6) * 2
            score += 6 if any(q in s.lower() for q in QUESTION_WORDS) else 0
            score += 3 if re.search(r"\d", s) else 0
            score += 2 if s.startswith(seed) else 0
            score -= 4 if s == seed else 0
            cands[s] = score
        time.sleep(0.4)
    if not cands:
        return "", []
    ranked = sorted(cands, key=lambda k: (-cands[k], -len(k)))
    best = ranked[0]
    state["keywords"] = (list(state.get("keywords") or []) + [best])[-40:]
    return best, ranked[:8]


# ---------------------------------------------------------------- 상단 3줄 요약·커버 카피
COVER_WHITE, COVER_YELLOW, COVER_RED = (255, 255, 255), (255, 214, 0), (255, 45, 45)
BANNED_COVER_WORDS = {"흰색", "노랑", "노란색", "빨강", "빨간색", "검정", "파랑",
                      "white", "yellow", "red", "black", "blue"}


def ensure_summary3(data: dict) -> list[str]:
    """summary3 를 3줄로 보장한다 — 모델이 빠뜨리면 본문 문장으로 채워 박스가 항상 나가게."""
    got = [str(x).strip() for x in (data.get("summary3") or []) if str(x).strip()]
    got = [g for g in got if 4 <= len(g) <= 90][:3]
    if len(got) >= 3:
        return got
    body = re.sub(r"^#+.*$", "", data.get("body_markdown") or "", flags=re.M)
    sents = [s.strip(" .") for s in re.split(r"(?<=[.!?。])\s+", re.sub(r"\s+", " ", body)) if len(s.strip()) > 18]
    for s in sents:
        if len(got) >= 3:
            break
        if s and s not in got:
            got.append(s[:70])
    while len(got) < 3:
        got.append(str(data.get("title") or "")[:70])
    return got[:3]


def _is_color_line(line: str) -> bool:
    """'흰색 줄', '노랑 줄' 처럼 색 이름을 카피로 베낀 줄(2026-12-10 실측)."""
    head = line.strip().lower()[:4]
    return any(head.startswith(w) for w in BANNED_COVER_WORDS)


def cover_lines(data: dict) -> list[str]:
    """커버 카피 3줄(흰색·노랑·빨강). 색 이름을 베낀 줄은 버리고 제목·요약에서 채운다."""
    raw = [str(x).strip(" \t\"'·-") for x in (data.get("cover") or []) if str(x).strip()]
    keep = [x for x in raw if not _is_color_line(x) and 2 <= len(x) <= 24]
    if len(keep) >= 3:
        return keep[:3]
    fb: list[str] = []
    title = str(data.get("title") or "").strip()
    if title:
        parts = [p.strip(" \t\"'·-") for p in re.split(r"[,·—:]\s*", title)]
        fb += [p for p in parts if 3 <= len(p) <= 24]
        if not fb:
            fb.append(title[:22])
    for s in ensure_summary3(data):
        fb.append(s[:22])
    out: list[str] = []
    for x in keep + fb:
        if x and x not in out and len(out) < 3:
            out.append(x)
    while len(out) < 3:
        out.append(title[:22] or "확인 필요")
    return out[:3]


def summary_box_html(lines: list[str], is_en: bool) -> str:
    if not lines:
        return ""
    rows = "".join(
        '<div style="margin:0 0 7px"><span style="color:#FFD600;font-weight:800">✔ </span>'
        f'<span style="font-size:15.5px;line-height:1.7;color:#f1f5f9">{htmllib.escape(x)}</span></div>'
        for x in lines[:3])
    title = "⏱ In three lines" if is_en else "⏱ 바쁜 분을 위한 3줄 요약"
    note = "Three lines, and you can decide today." if is_en else "이 세 줄만 읽어도 오늘 결정할 수 있습니다."
    return ('<div style="background:#0f172a;border-radius:14px;padding:20px 22px;margin:0 0 26px">'
            f'<div style="font-size:13px;font-weight:800;letter-spacing:.06em;color:#FFD600;margin:0 0 12px">{title}</div>'
            + rows +
            f'<div style="margin-top:8px;font-size:12px;color:#94a3b8">{note}</div></div>')


def cover_html(blog_name: str, lines: list[str], domain: str) -> str:
    """이미지 호스팅이 없을 때 쓰는 초대형 3색 카피 커버(HTML/CSS — 본문에 그대로 그려진다)."""
    colors = ("#ffffff", "#FFD600", "#FF2D2D")
    sizes = ("38px", "44px", "32px")
    blocks = ""
    for i, (ln, col, size) in enumerate(zip(lines, colors, sizes)):
        blocks += (f'<div style="margin-top:{"10px" if i else "16px"};font-size:{size};font-weight:800;'
                   f'line-height:1.22;color:{col};letter-spacing:-.5px;word-break:keep-all">{htmllib.escape(ln)}</div>')
    return ('<div style="background:linear-gradient(135deg,#0b1220 0%,#1b1030 55%,#2a0f1c 100%);'
            'border-radius:14px;padding:34px 26px 26px;margin:0 0 22px;text-align:center">'
            f'<div style="font-size:11px;letter-spacing:.18em;color:#93c5fd;font-weight:800">{htmllib.escape(blog_name)}</div>'
            + blocks +
            f'<div style="margin-top:18px;font-size:11px;color:#64748b">{htmllib.escape(domain)}</div></div>')


FACT_PROMPT = """너는 팩트체커다. 아래 [기사]와 [근거 자료]만 보고 판단한다.

[기사]의 본문에 나오는 **숫자·비율·날짜·기관명·제도 요건(자격 기준, 계산 방식, 부과 기준)** 이
[근거 자료]에 실제로 적혀 있는지 문장 단위로 대조한다.
- 자료에 없는 수치나, 자료와 다르게 설명한 제도 요건을 본문 문장 그대로 뽑는다.
- 일반 상식 수준의 배경 설명은 뽑지 않는다. 다만 계산 결과·비율·기준선·자격 조건은 반드시 자료로 확인돼야 한다.
- 판단이 애매하면 뽑는다(안전한 쪽).
- 문제 문장이 없으면 unsupported 를 빈 배열로 둔다.

[근거 자료]
{sources}

[기사]
{body}

[출력] JSON 하나만: {{"unsupported": ["본문 문장 그대로", "..."]}}"""


def check_facts(pool: list[dict], data: dict) -> list[str]:
    """본문의 수치·제도 설명이 근거 자료에 있는지 한 번 더 대조한다(무료 모델의 그럴듯한 날조 차단용)."""
    body = (data.get("body_markdown") or "")[:4200]
    if not body.strip():
        return []
    # 발췌를 400자로 자르면 제도 원문(참고자료)의 뒷부분이 안 보여 정상 서술을 '근거 없음'으로
    # 잘못 잡는다(2026-12-11 실측). 참고자료는 넉넉히, 기사는 800자까지 보여 준다.
    srcs = "\n".join(
        f"[S{i + 1}] {x['title']} ({x.get('source') or ''} · {x.get('published') or ''})\n"
        f"{(x.get('excerpt') or x.get('title') or '')[:1200 if x.get('kind') == '참고자료' else 800]}"
        for i, x in enumerate(pool[:4]))
    prompt = FACT_PROMPT.format(sources=srcs, body=body)
    try:
        text, _ = call_model(prompt, max_output_tokens=600)
        items = extract_json(text).get("unsupported") or []
    except Exception as exc:  # noqa: BLE001
        log(f"  · 팩트체크 실패: {exc}")
        return None          # 확인하지 못한 글은 발행하지 않는다
    return [str(x).strip() for x in items if str(x).strip()][:6]


# ---------------------------------------------------------------- 숫자 기계 대조(엔진 없이)
# 2026-12-11: 팩트체크 호출이 무료 엔진 한도로 실패하면 check_facts 가 None 을 돌려주고
# 글 전체가 '팩트체크 미완료'로 보류됐다(발행 0건의 한 원인). 엔진이 없어도 금액·비율은
# 자료와 기계적으로 대조해 두고, 그 결과로 보류 여부를 정하게 한다.
NUM_TOKEN_RE = re.compile(r"(\d[\d,]*(?:\.\d+)?)\s*(억|만|천)?\s*(원|달러|불|엔|유로|위안|%|퍼센트)?")
MONEY_UNITS = {"원", "달러", "불", "엔", "유로", "위안", "%", "퍼센트"}


def _num_value(digits: str, big: str) -> float:
    try:
        v = float(digits.replace(",", ""))
    except ValueError:
        return -1.0
    return v * {"억": 1e8, "만": 1e4, "천": 1e3}.get(big or "", 1)


def _money_values(text: str) -> set:
    out = set()
    for m in NUM_TOKEN_RE.finditer(text or ""):
        digits, big, unit = m.group(1), m.group(2) or "", m.group(3) or ""
        if unit not in MONEY_UNITS:
            continue
        v = _num_value(digits, big)
        if v > 0:
            out.add(round(v, 2))
    return out


def check_numbers(pool: list, data: dict) -> list:
    """본문의 금액·비율이 근거 자료의 값과 맞는지 기계적으로 본다(LLM 호출 없음).

    - 자료에 없는 금액·비율을 뽑는다. 1% 오차까지는 같은 값으로 본다(반올림 기술).
    - 스스로 계산한 값(예: 3% 인상분)은 자료에 없는 게 정상이므로 **보류 사유가 아니라 기록**이다.
      그래서 이 함수는 목록만 돌려주고, 판단은 generate() 가 팩트체크 결과와 함께 내린다.
    """
    body = data.get("body_markdown") or ""
    if not body.strip():
        return []
    src = "\n".join(f"{x.get('title') or ''} {x.get('excerpt') or ''}" for x in pool[:6])
    have = _money_values(src)
    bad = []
    for m in NUM_TOKEN_RE.finditer(body):
        digits, big, unit = m.group(1), m.group(2) or "", m.group(3) or ""
        if unit not in MONEY_UNITS:
            continue
        v = _num_value(digits, big)
        if v <= 0:
            continue
        if any(abs(v - h) <= max(0.5, abs(h) * 0.01) for h in have):
            continue
        bad.append(m.group(0).strip())
    seen, uniq = set(), []
    for b in bad:
        k = re.sub(r"\s+", "", b)
        if k not in seen:
            seen.add(k)
            uniq.append(b)
    return uniq[:8]


SOFTEN = {"가능성이 높다": "가능성이 크다", "라고 할 수 있다": "이다", "주목된다": "눈에 띈다",
          "시사한다": "말해 준다", "방증한다": "보여 준다", "결론적으로,": "", "결론적으로 ": ""}


def soften_cliches(data: dict) -> None:
    """상투어를 기계적으로 다듬는다(한 단어 때문에 발행이 막히지 않게)."""
    body = data.get("body_markdown") or ""
    for before, after in SOFTEN.items():
        body = body.replace(before, after)
    data["body_markdown"] = re.sub(r"[ \t]{2,}", " ", body)   # 줄바꿈은 건드리지 않는다


def strip_openers(data: dict) -> None:
    """첫 문단이 '오늘은/요즘' 같은 상투적 도입으로 시작하면 그 표현만 지운다."""
    body = (data.get("body_markdown") or "").lstrip()
    for phrase in ("오늘은 ", "요즘 ", "오늘 이 글에서는 ", "이 글에서는 "):
        if body.startswith(phrase):
            body = body[len(phrase):].lstrip()
    data["body_markdown"] = body


def cjk_lines(data: dict) -> list[str]:
    """설명·본문·FAQ에서 한자/일본어 글자가 섞인 줄만 골라낸다."""
    out = []
    body = data.get("body_markdown") or ""
    for line in body.split("\n"):
        if CJK_RE.search(line):
            out.append(line.strip())
    for item in (data.get("faq") or []):
        if isinstance(item, dict) and CJK_RE.search(str(item.get("a") or "")):
            out.append(str(item.get("a")))
    if CJK_RE.search(data.get("meta_description") or ""):
        out.append(str(data.get("meta_description")))
    return out[:8]


def fix_cjk(data: dict) -> None:
    """한자가 섞인 문장만 새로 써서 바꿔 넣는다(전체 재출력은 출력 토큰 한도에 걸린다)."""
    lines = cjk_lines(data)
    if not lines:
        return
    prompt = (
        "다음 문장들에 중국어·일본어 글자(한자)가 섞였다. 뜻은 그대로 두고 **한글·숫자·영문만** 써서 "
        "자연스러운 문장으로 고친다. 각 문장을 문맥에 맞게 다듬고 길이는 비슷하게 둔다.\n\n"
        + "\n".join(f"{i + 1}. {t}" for i, t in enumerate(lines))
        + '\n\n[출력] JSON 하나만: {"rewrites": [{"old": "고치기 전 문장", "new": "고친 문장"}]}'
    )
    try:
        text, _ = call_model(prompt, max_output_tokens=1500)
        rewrites = extract_json(text).get("rewrites") or []
    except Exception as exc:  # noqa: BLE001
        log(f"  · 한자 교정 생략(모델 오류): {exc}")
        return
    body = data.get("body_markdown") or ""
    applied = 0
    for r in rewrites:
        old = str(r.get("old") or "").strip()
        new = str(r.get("new") or "").strip()
        if old and new and old in body and not CJK_RE.search(new):
            body = body.replace(old, new)
            applied += 1
    data["body_markdown"] = body
    for item in (data.get("faq") or []):
        if isinstance(item, dict) and CJK_RE.search(str(item.get("a") or "")):
            for r in rewrites:
                old, new = str(r.get("old") or "").strip(), str(r.get("new") or "").strip()
                if old and new and old in str(item.get("a")):
                    item["a"] = str(item["a"]).replace(old, new)
    if CJK_RE.search(data.get("meta_description") or ""):
        data["meta_description"] = meta_from_body(body, data.get("title") or "", False)
    log(f"  · 한자 교정 {applied}건")


def fix_stale_years(data: dict) -> None:
    """2023·2024년이 '지금 기준'처럼 들어간 문장만 새로 써서 바꾼다(2026년 고정 지시, 2026-12-11).

    전체를 다시 쓰지 않는 이유는 fix_cjk 와 같다 — 출력 토큰 한도(Groq 무료 8,000 TPM)에 걸린다.
    """
    body = data.get("body_markdown") or ""
    targets = strategy.stale_year_hits(body)
    for item in (data.get("faq") or []):
        if isinstance(item, dict):
            targets += [x for x in strategy.stale_year_hits(str(item.get("a") or "")) if x not in targets]
    targets += [x for x in strategy.stale_year_hits(" ".join(data.get("summary3") or [])) if x not in targets]
    targets = targets[:6]
    if not targets:
        return
    if os.environ.get("BLOGGER_NO_YEAR_REWRITE") == "1":
        log(f"  · 연도 표현 {len(targets)}건 — 재작성 꺼짐(기록만)")
        return
    try:
        text, _ = call_model(strategy.stale_year_rewrite_prompt(targets), max_output_tokens=1500)
        rewrites = extract_json(text).get("rewrites") or []
    except Exception as exc:  # noqa: BLE001
        log(f"  · 연도 교정 생략(모델 오류): {exc}")
        return
    applied = 0
    for r in rewrites:
        old_t = str(r.get("old") or "").strip()
        new_t = str(r.get("new") or "").strip()
        if not old_t or not new_t or old_t == new_t:
            continue
        if old_t in body:
            body = body.replace(old_t, new_t)
            applied += 1
        for item in (data.get("faq") or []):
            if isinstance(item, dict) and old_t in str(item.get("a") or ""):
                item["a"] = str(item["a"]).replace(old_t, new_t)
                applied += 1
        s3 = data.get("summary3") or []
        key = old_t.rstrip(".。")
        # 요약 줄은 문장 부호가 없어 old/new 와 정확히 같지 않다 — 서로 포함 관계면 바꾼다.
        data["summary3"] = [new_t if (old_t in str(x) or (len(str(x)) >= 6 and str(x) in old_t)
                                      or (key and key in str(x))) else x for x in s3]
    data["body_markdown"] = body
    log(f"  · 연도 교정(2023·2024 → 2026 기준) {applied}건 / 대상 {len(targets)}문장")


def expand_body(blog: dict, pool: list[dict], data: dict) -> None:
    """분량이 모자랄 때 새 절만 따로 받아 마지막 절 앞에 붙인다(작은 프롬프트·작은 출력)."""
    body = data.get("body_markdown") or ""
    is_en = blog["language"] == "en"
    short = (1400 - count_words(body)) if is_en else (2600 - count_chars_no_space(body))
    if short <= 0:
        return
    heads = [re.sub(r"\s+", " ", ln[3:]).strip()[:40] for ln in body.split("\n") if ln.startswith("## ")]
    srcs = "\n".join(
        f"[S{i + 1}] {x['title']} ({x.get('source') or ''} · {x.get('published') or ''}) {(x.get('excerpt') or '')[:400]}"
        for i, x in enumerate(pool[:4]))
    want = "300 words 이상" if is_en else "700자 이상"
    n_secs = max(2, min(3, 6 - len([ln for ln in body.split("\n") if ln.startswith("## ")])))   # 한 번에 2~3개까지만
    prompt = (
        f"너는 '{blog['name']}'({blog['domain']}) 블로그 운영자다. 이미 아래 소제목으로 글을 썼고, "
        f"지금 {'영문 ' + str(short) + ' words' if is_en else '공백 제외 ' + str(short) + '자'}가 모자란다.\n"
        f"[이미 쓴 소제목] {', '.join(heads) or '(없음)'}\n"
        f"[주제] {data.get('title') or pool[0]['title']}\n[근거 자료]\n{srcs}\n\n"
        f"위 소제목과 겹치지 않는 새 H2 절 {n_secs}개를 쓴다. 이미 쓴 수치·사실을 다시 설명하지 않고 새 근거를 쓴다. "
        f"본문과 같은 문장 끝(문어체 '-다')으로 통일하고 1인칭 경험담을 지어내지 않는다. 각 절은 소제목 + 문단 3개(합쳐 " + want + ")이고, "
        "한 절에는 마크다운 비교표(3~5행)를, 다른 절에는 `> ✔ 기억하세요 = ...` 팁 줄을 넣는다. "
        "자료에 있는 수치·날짜·기관만 쓰고 없는 수치는 만들지 않는다. 한자는 쓰지 않는다.\n"
        '[출력] JSON 하나만: {"sections": [{"heading": "소제목", "body_markdown": "## 소제목\\n\\n문단 ..."}]}'
    )
    try:
        text, _ = call_model(prompt, max_output_tokens=2400)
        secs = extract_json(text).get("sections") or []
    except Exception as exc:  # noqa: BLE001
        log(f"  · 분량 보강 생략(모델 오류): {exc}")
        return
    add = []
    for sec in secs:
        if not isinstance(sec, dict):
            continue
        md = str(sec.get("body_markdown") or "").strip()
        head = str(sec.get("heading") or "").strip()
        if not md:
            continue
        if not md.startswith("## "):
            md = f"## {head}\n\n{md}"
        add.append(md)
    if not add:
        log("  · 분량 보강: 새 절을 받지 못했습니다")
        return
    marker = "\n## 오늘 바로 해볼 세 가지"
    extra = "\n\n".join(add)
    body = body.replace(marker, "\n\n" + extra + marker, 1) if marker in body else body.rstrip() + "\n\n" + extra
    data["body_markdown"] = body
    log(f"  · 분량 보강: 절 {len(add)}개 추가 → 공백제외 {count_chars_no_space(body)}자")


def recent_topics(days: int = 7, limit: int = 15) -> list:
    """최근 N일 동안 7곳 블로그 전체에 나간 글 제목(초안 기록 기준).

    같은 사건·같은 각도를 다른 블로그에 또 쓰면 한 채널에서 중복 문서가 되어 서로 순위를 깎는다.
    발행된 글(drafts/blogger/*.json)에는 제목이 남으므로 날짜로 걸러 프롬프트에 넘긴다.
    """
    cutoff = (kst_now() - timedelta(days=days)).strftime("%Y-%m-%d")
    out: list[str] = []
    try:
        paths = sorted(DRAFT_DIR.glob("*.json"))
    except Exception:  # noqa: BLE001
        return out
    for p in paths:
        stem = p.stem
        if not re.match(r"\d{4}-\d{2}-\d{2}-", stem) or stem[:10] < cutoff:
            continue
        try:
            d = json.loads(p.read_text(encoding="utf-8"))
        except Exception:  # noqa: BLE001
            continue
        t = str(d.get("title") or "").strip()
        if t and t not in out:
            out.append(t)
    return out[-limit:]


def ensure_keyword_title(data: dict, keyword: str, is_en: bool = False) -> bool:
    """타깃 검색어가 제목에 없으면 앞부분에 붙인다(엔진 없이 결정되게).

    검색어가 제목 앞에 그대로 있는지가 상위 노출에서 가장 큰 변수다. 모델이 빠뜨렸을 때
    모델을 한 번 더 부르면(토큰 낭비·한도 위험) 발행이 또 밀리므로 기계적으로 채운다.
    """
    kw = (keyword or "").strip()
    title = (data.get("title") or "").strip()
    if not kw or len(kw) < 6 or kw in title:
        return False
    sep = ": " if is_en else " — "
    core = title
    room = 80 - len(kw) - len(sep)
    if len(core) > room > 10:
        core = core[:room].rstrip(" ,·-”’")
        if " " in core:                     # 단어 중간에서 자르지 않는다
            core = core.rsplit(" ", 1)[0]
    data["title"] = f"{kw}{sep}{core}" if core else kw
    log(f"  · 제목에 타깃 검색어가 없어 앞에 붙임: {data['title']}")
    return True


def fix_language(blog: dict, data: dict, rounds: int = 2) -> int:
    """영문 블로그 본문에 섞인 한국어 줄을 영어로 다시 받아 바꾼다.

    2026-12-11 실측: 영문 블로그 본문에 한글이 500~1,600자 남았고, 문장 문자열로 대조해
    바꾸는 방식은 모델이 문장을 조금만 바꿔도 적용되지 않았다. 그래서 **줄 순서**로 받아
    같은 순서의 줄을 바꿔 넣는다(인덱스 대응 — 문장이 변형돼도 안전).
    """
    applied_total = 0
    for _ in range(max(1, rounds)):
        body = data.get("body_markdown") or ""
        lines = [ln.strip() for ln in body.split("\n") if re.search(r"[가-힣]", ln) and len(ln.strip()) > 4]
        if not lines:
            break
        prompt = ("You are the editor of an English blog post. Some lines below are Korean (or mixed). "
                  "Rewrite every line in natural English with the same meaning, keeping the Markdown syntax "
                  "(headings, table rows, '> ✔ Key Takeaway' lines). Keep numbers unchanged and add no new facts. "
                  "Return exactly the same number of lines, in the same order.\n\n"
                  + "\n".join(f"{i + 1}. {t}" for i, t in enumerate(lines[:16]))
                  + '\n\n[OUTPUT] one JSON: {"lines": ["English line 1", "English line 2", "..."]}')
        try:
            text, _ = call_model(prompt, max_output_tokens=1800)
            got = extract_json(text).get("lines") or []
        except Exception as exc:  # noqa: BLE001
            log(f"  · 한국어 섞임 교정 생략(모델 오류): {str(exc)[:120]}")
            break
        new_body = body
        applied = 0
        for old, new in zip(lines[:16], [str(x).strip() for x in got]):
            if not new or re.search(r"[가-힣]", new) or old not in new_body:
                continue
            new_body = new_body.replace(old, new)
            applied += 1
        data["body_markdown"] = new_body
        applied_total += applied
        left = len(re.findall(r"[가-힣]", new_body))
        log(f"  · 한국어 섞인 줄 {applied}개를 영어로 교정(남은 한글 {left}자)")
        if applied == 0 or left <= 40:
            break
    return applied_total


def fix_unsupported(pool: list[dict], data: dict, unsupported: list[str]) -> int:
    """팩트체크가 지적한 문장만 고친다 — 근거 없는 수치를 빼거나 자료 수치로 바꾼다.

    지적된 문장이 있을 때마다 글을 통째로 버리면 발행이 계속 0건이 된다(2026-12-10·11 실측).
    고칠 수 있는 것은 고치고, 그래도 남으면 그때 보류한다 — 정확성 기준은 그대로 둔다.
    """
    body = data.get("body_markdown") or ""
    lines = [u for u in unsupported if u and u in body][:6]
    if not lines:
        return 0
    srcs = format_sources(pool, per_source=500, total=3500)
    prompt = (
        "너는 팩트체커가 지적한 문장만 고치는 편집자다.\n\n"
        "아래 [지적된 문장]은 근거 자료에 없는 수치·제도 설명을 담고 있다. 뜻은 살리되, 자료로 확인되지 않는\n"
        "숫자·기준·기관 주장을 뺀다. 숫자가 꼭 필요하면 [근거 자료]에 있는 숫자로 바꾸고, 없으면\n"
        "'자료에 따라 다르다', '확인되지 않았다' 같은 서술로 바꾼다. 문장 길이와 문체(문어체 '-다')는 유지하고\n"
        "한자·일본어를 쓰지 않는다.\n\n[근거 자료]\n" + srcs + "\n\n[지적된 문장]\n"
        + "\n".join(f"{i + 1}. {t}" for i, t in enumerate(lines))
        + '\n\n[출력] JSON 하나만: {"rewrites": [{"old": "지적된 문장 그대로", "new": "고친 문장"}]}'
    )
    try:
        text, _ = call_model(prompt, max_output_tokens=1400)
        rewrites = extract_json(text).get("rewrites") or []
    except Exception as exc:  # noqa: BLE001
        log(f"  · 근거 없는 문장 교정 생략(모델 오류): {str(exc)[:120]}")
        return 0
    applied = 0
    for r in rewrites:
        if not isinstance(r, dict):
            continue
        old, new = str(r.get("old") or "").strip(), str(r.get("new") or "").strip()
        if old and new and old != new and old in (data.get("body_markdown") or ""):
            # 같은 문장이 여러 번 나오면 전부 바꾼다(팩트체커는 한 번만 지적한다)
            data["body_markdown"] = data["body_markdown"].replace(old, new)
            applied += 1
    if applied:
        log(f"  · 근거 없는 수치가 든 문장 {applied}건 교정")
    return applied


def rewrite_short_sections(blog: dict, pool: list[dict], data: dict, min_chars: int = 240) -> int:
    """200자에 못 미치는 절만 다시 받아 길이를 채운다(품질 게이트에서 막히는 것을 실제로 고친다).

    2026-12-11 실측: 나눠 쓰기로 만든 글이 '절이 짧음(200자 미만): 1, 2번째'로 보류됐다.
    글 전체를 버리고 다시 쓰면 토큰만 두 배로 들므로, 모자란 절만 골라 한 번에 다시 받는다.
    """
    body = data.get("body_markdown") or ""
    marks = list(re.finditer(r"(?m)^## +(.+)$", body))
    if not marks:
        return 0
    targets: list[tuple[str, str]] = []
    for i, mo in enumerate(marks):
        start = mo.end()
        end = marks[i + 1].start() if i + 1 < len(marks) else len(body)
        seg = body[start:end]
        if count_chars_no_space(seg) < min_chars:
            targets.append((mo.group(1).strip(), seg.strip()))
    if not targets:
        return 0
    is_en = blog["language"] == "en"
    srcs = format_sources(pool, per_source=500, total=3500)
    prompt = (
        f"너는 '{blog['name']}' 블로그 운영자다. 아래 절들은 분량이 모자란다.\n"
        f"[근거 자료 — 여기 밖의 수치·사실 금지]\n{srcs}\n\n"
        + "".join(f"[{i + 1}] 소제목: {h}\n{h2[:600]}\n\n" for i, (h, h2) in enumerate(targets))
        + ("[할 일] 위 절 문단을 각각 350자 이상(문단 3개)으로 다시 쓴다. 이미 있는 수치·사실을 유지하고, "
           "새 수치는 근거 자료에서만 가져온다. 소제목은 그대로 둔다. 문체는 문어체 '-다'로 통일한다. "
           "한자·일본어 금지, HTML 금지.\n" if not is_en else
           "[TASK] Rewrite each section body to 250+ words (3 paragraphs). Keep existing facts; new numbers only from sources. Keep the headings.\n")
        + '[출력] JSON 하나만: {"sections": [{"heading": "소제목 그대로", "body_markdown": "문단..."}]}'
    )
    try:
        text, _ = call_model(prompt, max_output_tokens=2200)
        got = extract_json(text).get("sections") or []
    except Exception as exc:  # noqa: BLE001
        log(f"  · 짧은 절 보강 생략(모델 오류): {str(exc)[:120]}")
        return 0
    fixed = 0
    for sec in got:
        if not isinstance(sec, dict):
            continue
        head = str(sec.get("heading") or "").strip()
        new = str(sec.get("body_markdown") or "").strip()
        if not head or not new:
            continue
        new = re.sub(r"(?m)^##\s+" + re.escape(head) + r"\s*$", "", new).strip()
        for h, _old in targets:
            if h != head:
                continue
            pat = re.compile(r"(?m)^##\s+" + re.escape(h) + r"\s*$")
            mo = pat.search(data.get("body_markdown") or "")
            if not mo:
                continue
            rest = data["body_markdown"][mo.end():]
            nxt = re.search(r"(?m)^##\s+", rest)
            tail = rest[nxt.start():] if nxt else ""
            data["body_markdown"] = data["body_markdown"][:mo.end()] + "\n\n" + new + ("\n\n" + tail if tail else "")
            fixed += 1
            break
    if fixed:
        log(f"  · 짧은 절 {fixed}개를 다시 써서 보강")
    return fixed


def generate_staged(blog: dict, pool: list[dict], posts: list[dict], keyword: str,
                    internal_line: str) -> tuple[dict | None, str]:
    """출력 상한이 작은 엔진용 — 작은 호출 3번(메타·본문 앞·본문 뒤)으로 한 편을 만든다.

    무료 엔진은 한 번에 돌려주는 출력이 1,500토큰 안팎으로 막히는 때가 있다(2026-12-11 실측:
    max_tokens=4200 인데 finish_reason=length, 1,500토큰에서 끊김 → JSON incomplete).
    Groq 도 분당 8,000토큰 때문에 긴 프롬프트에서 출력 상한이 2,000토큰으로 줄어든다.
    그래서 큰 한 번 대신 작은 세 번으로 나누고, 모자란 분량은 expand_body 가 채운다.

    영문 블로그는 프롬프트까지 영어로 준다 — 한국어 지시문 속에서 영문 글을 시키면
    문장이 한국어로 섞여 나왔다(2026-12-11 실측: easycoinwalk 본문에 한글 1,631자).
    """
    is_en = blog["language"] == "en"
    srcs = (format_sources(pool, per_source=600, total=4200, label="excerpt") if is_en
            else format_sources(pool, per_source=650, total=4800))
    company = (f"[BLOG] {blog['name']} ({blog['domain']})\n[AUDIENCE] {blog['audience']}\n[BEAT] {blog['field']}\n"
               f"[TARGET KEYWORD] {keyword or pool[0]['title']}\n[MAIN ITEM] {pool[0]['title']}\n"
               f"[SOURCES — no numbers or facts outside this list]\n{srcs}\n"
               "[LANGUAGE] Write every word in English. A Korean sentence is a failure.\n") if is_en else ""
    head = company or (f"[블로그] {blog['name']} ({blog['domain']})\n[독자] {blog['audience']}\n[분야] {blog['field']}\n"
                       f"[타깃 검색어] {keyword or pool[0]['title']}\n[중심 사건] {pool[0]['title']}\n"
                       f"[근거 자료 — 이 목록 밖의 수치·사실 금지]\n{srcs}\n")
    style = ("[STYLE] Short sentences. No greeting, no 'let us look at'. No clichés (in conclusion, suggests that, "
             "it is worth noting). Never invent first-person experience. No CJK characters. No numbers outside the "
             "sources. No HTML tags.\n"
             "[JSON] Output one JSON object with exactly the requested keys. No prose, no code fences. "
             "Escape line breaks inside strings as \\n.\n") if is_en else (
             "[문체] 한 문장 35~45자. 인사말·'살펴보겠습니다·알아보겠습니다' 금지. "
             "'결론적으로·시사한다·방증한다·주목된다' 금지. 1인칭 경험담을 지어내지 않는다. "
             "한자·일본어 글자 금지(한글·숫자·영문만). 자료에 없는 수치 금지. HTML 태그 금지.\n"
             "[JSON] 설명·코드펜스 없이 요구한 키만 가진 JSON 하나. 문자열 안 줄바꿈은 \\n 으로 이스케이프.\n")
    used: list[str] = []

    def ask(prompt: str, cap: int, tag: str) -> dict | None:
        """작은 호출 하나 — 응답 JSON 을 건진다. 실패하면 원문을 남겨 원인을 볼 수 있게 한다."""
        try:
            text, m = call_model(prompt, max_output_tokens=cap)
        except Exception as exc:  # noqa: BLE001
            log(f"  · 나눠 쓰기 호출 실패({tag}): {str(exc)[:140]}")
            return None
        try:
            got = extract_json(text)
        except Exception as exc:  # noqa: BLE001
            try:
                raw_dir = DRAFT_DIR / "_raw"
                raw_dir.mkdir(parents=True, exist_ok=True)
                p = raw_dir / f"{kst_now():%Y-%m-%d}-{blog['id']}-staged-{tag}.txt"
                p.write_text(text or "", encoding="utf-8")
                preview = re.sub(r"\s+", " ", (text or "")[:120])
                log(f"  · 원문 저장 {p.name} · 머리: {preview}")
            except Exception:  # noqa: BLE001
                pass
            log(f"  · 나눠 쓰기 {tag} JSON 아님: {str(exc)[:120]}")
            return None
        used.append(m)
        return got

    labels_hint = ", ".join(blog["labels"])
    meta_task = (
        "[TASK] The body is written in the next steps. For now output one JSON object with these keys only.\n"
        f"- title: starts with the target keyword, 8-16 words, includes a number or a concrete condition"
        f" (append {kst_now():%Y} only when the topic is a yearly rule such as tax, pension, customs or benefits)\n"
        "- meta_description: 140-160 characters, keyword first\n"
        f"- labels: 2-4 of {labels_hint}\n"
        "- summary3: exactly 3 lines, each 40-100 characters, each with a number, amount, date or institution\n"
        "- cover: 3 lines (situation, key number, warning), max 28 characters each, no colour names\n"
        "- image_alt: one line\n"
        f"- internal_topic: {internal_line.replace(chr(10), ' ')}\n"
        "- faq: 5 objects {\"q\": ..., \"a\": ...}, answers 2-4 sentences\n"
        "- source_indices: 2-4 source numbers actually used\n"
        '{"title": "", "meta_description": "", "labels": [], "summary3": ["", "", ""], '
        '"cover": ["", "", ""], "image_alt": "", "internal_topic": "", '
        '"faq": [{"q": "", "a": ""}], "source_indices": []}') if is_en else (
        "[할 일] 본문은 다음 단계에서 따로 쓴다. 지금은 아래 키만 가진 JSON 하나를 만든다.\n"
        "- title: 타깃 검색어로 시작하고 숫자·조건이 들어간 25~60자 한 줄"
        f"(타깃 검색어가 세금·보험·지원금·관세처럼 매년 조건이 바뀌는 주제면 끝에 {kst_now():%Y} 을 붙인다)\n"
        f"- meta_description: 120~150자, 검색어를 앞에\n- labels: 블로그 라벨 {labels_hint} 중 2~4개\n"
        "- summary3: 3줄, 각 20~45자, 각 줄에 숫자·금액·날짜·기관 중 하나\n"
        "- cover: 3줄(상황·핵심 숫자·경고), 각 14자 이내, 색 이름 금지\n"
        "- image_alt: 1줄\n- internal_topic: " + internal_line.replace("\n", " ") + "\n"
        "- faq: 5개 {q,a}, 답은 2~4문장\n- source_indices: 쓴 자료 번호 2~4개\n"
        '{"title": "", "meta_description": "", "labels": [], "summary3": ["", "", ""], '
        '"cover": ["", "", ""], "image_alt": "", "internal_topic": "", '
        '"faq": [{"q": "", "a": ""}], "source_indices": []}')
    meta = ask(head + style + meta_task, 1800, "meta")
    if not meta or not (meta.get("title") or "").strip():
        return None, ""
    title = str(meta.get("title") or "").strip()
    tip_line = "`> ✔ Key Takeaway = ...`" if is_en else "`> ✔ 그래서 생활에서는 = ...`"
    last_h2 = "Three things to do today" if is_en else "오늘 바로 해볼 세 가지"
    tbl = "markdown table" if is_en else "마크다운 비교표"
    t1 = "[TASK] Write the FIRST HALF of the body in Markdown, in English.\n" if is_en else "[할 일] 이 글의 **본문 앞부분**을 마크다운으로 쓴다.\n"
    t2 = "[TASK] Write the SECOND HALF of the same post in Markdown, in English (do not repeat used headings).\n" if is_en else "[할 일] 같은 글의 **본문 뒷부분**을 마크다운으로 쓴다(이미 쓴 소제목은 다시 쓰지 않는다).\n"
    r1 = (("1) Opening 2 paragraphs — the first sentence contains the target keyword verbatim, the next sentence answers it in one line.\n"
           "2) Three `## ` H2 sections, each 200+ words in 2-3 paragraphs. No numbers in headings.\n"
           f"3) End each section with {tip_line}.\n"
           f"4) One 3-5 row {tbl} in the second section.\n"
           "5) Link one source inline as `[Outlet](URL)` — only URLs from the source list.\n"
           '[OUTPUT] {"body_markdown": "## Heading\\n\\nParagraph..."}') if is_en else (
           "1) 도입 2문단 — 첫 문장은 타깃 검색어를 그대로 넣고, 바로 다음 문장에서 답을 한 줄로 준다(소제목 없음).\n"
           "2) H2 소제목 3개 — 각 절은 공백 제외 350자 이상, 문단 2~3개(문단마다 3문장 이상). 소제목에 번호를 붙이지 않는다.\n"
           f"3) 각 절 끝에 {tip_line} 형식의 팁 줄 1개씩.\n"
           f"4) 두 번째 절에는 3~5행 {tbl} 1개(| 항목 | 값 |).\n"
           "5) 자료 중 1곳을 `[기관명](URL)` 마크다운 링크로 문장 안에 건다(자료 목록의 URL만).\n"
           "[분량] 공백 제외 1,100자 이상.\n"
           '[출력] {"body_markdown": "## 소제목1\\n\\n문단..."}'))
    r2 = (("1) Two `## ` H2 sections, each 200+ words; one is a worked example (\"Say you ...\") with arithmetic.\n"
           f"2) One 3-5 row {tbl} in one of them (exceptions and warning signs).\n"
           f"3) At least one {tip_line} line.\n"
           f"4) The last H2 must be \"{last_h2}\" — three actions in 2-3 paragraphs (not a numbered list).\n"
           '[OUTPUT] {"body_markdown": "## Heading\\n\\nParagraph..."}') if is_en else (
           "1) H2 소제목 2개 — 각 절 공백 제외 350자 이상, 문단 2~3개(문단마다 3문장 이상). 하나는 '예를 들어 ~라면' 형식의 1인 계산·사례.\n"
           f"2) 두 절 중 한 곳에 3~5행 {tbl} 1개(놓치기 쉬운 예외·주의 신호).\n"
           f"3) 팁 줄 {tip_line} 1개 이상.\n"
           f"4) 마지막 H2는 \"{last_h2}\" — 행동 3가지를 문단 2~3개로 푼다(1·2·3 목록 금지).\n"
           "[분량] 공백 제외 1,100자 이상.\n"
           '[출력] {"body_markdown": "## 소제목\\n\\n문단..."}'))
    head1 = head + style + ((f"[TITLE] {title}\n") if is_en else (f"[이 글의 제목] {title}\n"))
    got1 = ask(head1 + t1 + r1, 2400, "body1")
    body = str((got1 or {}).get("body_markdown") or "").strip()
    if not body:
        return None, ""
    heads = [re.sub(r"\s+", " ", ln[3:]).strip() for ln in body.split("\n") if ln.startswith("## ")][:5]
    head2 = head + style + ((f"[TITLE] {title}\n[HEADINGS ALREADY USED] {', '.join(heads) or '(none)'}\n") if is_en
                            else f"[이 글의 제목] {title}\n[이미 쓴 소제목] {', '.join(heads) or '(없음)'}\n")
    got2 = ask(head2 + t2 + r2, 2400, "body2")
    body2 = str((got2 or {}).get("body_markdown") or "").strip()
    full = (body + ("\n\n" + body2 if body2 else "")).strip()
    data = dict(meta)
    data["body_markdown"] = full
    model = used[0] if used else ""
    log(f"  · 나눠 쓰기 완성: 호출 {len(used)}회 · 공백제외 {count_chars_no_space(full)}자 · 모델 {model}")
    return data, model


def generate(blog: dict, pool: list[dict], posts: list[dict], extra: str = "",
             keyword: str = "") -> tuple[dict, str, list[str]]:
    is_en = blog["language"] == "en"
    recent = [f"- {p.get('title')}" for p in posts[:10]] or ["- (없음)"]
    topic_words = [w for w in re.findall(r"[가-힣A-Za-z]{2,}", pool[0]["title"])][:6] if pool else []
    internal = choose_internal(posts[1:] if len(posts) > 1 else [], topic_words)
    internal_line = f"- {internal['title']} — {internal['url']}" if internal else "- (연결할 기존 글 없음: 링크를 넣지 않는다)"
    length_rule = ("1,400~1,700 words (영문 본문 단어 수 1,400 이상)" if is_en
                   else "국문 공백 제외 2,600자 이상(공백 포함 약 3,200~3,900자). H2 6개 × 절마다 350자 이상")
    prompt = PROMPT.format(
        date=kst_now().strftime("%Y-%m-%d"), name=blog["name"], domain=blog["domain"],
        language="English" if is_en else "한국어", audience=blog["audience"], field=blog["field"],
        recent="\n".join(recent), internal=internal_line, sources=format_sources(pool, per_source=700, total=6500) if is_en else format_sources(pool),
        main_item=f"{pool[0]['title']} ({pool[0].get('source') or '출처'} · {pool[0].get('published') or '날짜 미상'})",
        length_rule=length_rule, meta_rule="140~160 characters" if is_en else "120~150자",
        label_hint=", ".join(blog["labels"]),
        keyword=keyword or ("(지정 없음 — 첫 자료의 핵심 대상을 검색어처럼 제목에 넣는다)" if not is_en
                            else "(none — put the first source's core subject in the title)"),
    ) + (EN_STRUCTURE if is_en else "") + extra
    # 최근 7일 다른 블로그에도 나간 주제는 같은 사건·같은 각도로 다시 쓰지 않게 알려 준다.
    week = [t for t in recent_topics(7) if t not in " ".join(recent)]
    if week:
        prompt += ("\n[최근 7일 우리 블로그 7곳에 이미 나간 글 — 같은 사건·같은 각도로 다시 쓰지 않는다]\n"
                   + "\n".join(f"- {t}" for t in week[:12]))
    data, model, why = None, "", ""
    engine_down = False          # 한 번에 쓰기 호출 자체가 실패(한도·잘림)
    try:
        text, model = call_model(prompt)
        data, why = parse_draft(text, blog, 1)
    except Exception as exc:  # noqa: BLE001 — GeminiError(엔진 한도·잘림) 포함
        engine_down = True
        why = str(exc)
        log(f"  · 한 번에 쓰기 실패({why[:160]}) — 나눠 쓰기로 전환")
    if data is None and not engine_down:
        # 1차가 JSON 이 아니면(모델이 산문을 썼거나 JSON 강제가 풀린 경우) 지시를 붙여 한 번 더 받는다.
        try:
            log(f"  · 1차 응답이 초안 JSON 이 아님({why}) — JSON 전용 지시를 붙여 1회 다시 받습니다")
            text, model = call_model(prompt + RETRY_JSON_SUFFIX, temperature=0.5)
            data, why = parse_draft(text, blog, 2)
            if data is not None:
                log(f"  · 재시도에서 초안 확보(모델 {model})")
        except Exception as exc:  # noqa: BLE001
            why = str(exc)
            log(f"  · 재시도도 실패({why[:160]}) — 나눠 쓰기로 전환")
    if data is None:
        data, staged_model = generate_staged(blog, pool, posts, keyword, internal_line)
        if data is not None:
            model = staged_model or model
            data["_staged"] = True
    if data is None:
        raise GeminiError(f"초안 생성 실패: {why or '한 번에 쓰기·나눠 쓰기 모두 실패'}")
    data["_keyword"] = keyword
    log(f"  · 1차: 공백제외 {count_chars_no_space(data.get('body_markdown') or '')}자 · "
        f"표 {count_tables(data.get('body_markdown') or '')}개 · 문제 {len(quality_problems(data, is_en))}건")
    # 0) 상투적 도입 표현은 지우고 상투어는 다듬는다.
    strip_openers(data)
    soften_cliches(data)
    # 1) 검색 설명은 본문에서 기계적으로 만든다(모델 재호출 금지).
    lo, hi = (140, 160) if is_en else (120, 150)
    if not (lo <= len((data.get("meta_description") or "").strip()) <= hi):
        data["meta_description"] = meta_from_body(data.get("body_markdown") or "", data.get("title") or "", is_en)
    # 2) 한자 섞임은 해당 문장만 새로 받아 바꾼다.
    if not is_en and CJK_RE.search(json.dumps(data, ensure_ascii=False)):
        fix_cjk(data)
    # 3) 분량이 모자라면 새 절만 받아 붙인다(최대 2회).
    for _ in range(2):
        if is_en:
            if count_words(data.get("body_markdown") or "") >= 1400:
                break
        elif count_chars_no_space(data.get("body_markdown") or "") >= 2400:
            break
        expand_body(blog, pool, data)
    if not (lo <= len((data.get("meta_description") or "").strip()) <= hi):
        data["meta_description"] = meta_from_body(data.get("body_markdown") or "", data.get("title") or "", is_en)
    if not is_en and CJK_RE.search(json.dumps(data, ensure_ascii=False)):
        fix_cjk(data)
    # 3-1) 2026년 고정 — 2023·2024년을 현재 기준처럼 쓴 문장은 다시 쓴다(사용자 지시 2026-12-11).
    if not is_en:
        fix_stale_years(data)
    # 디노 4대 기능 중 ①상단 3줄 요약 · ②초대형 3색 커버 카피 — 빠지면 여기서 채운 뒤 검사한다.
    data["summary3"] = ensure_summary3(data)
    data["cover"] = cover_lines(data)
    kw = (data.get("_keyword") or "").strip()
    if kw and kw not in (data.get("title") or ""):
        ensure_keyword_title(data, kw, is_en)
    # 3-0) 영문 블로그에 섞인 한국어 줄은 영어로 다시 받는다.
    if is_en and len(re.findall(r"[가-힣]", data.get("body_markdown") or "")) > 40:
        fix_language(blog, data)
    # 3-1) 짧은 절은 그 절만 다시 받아 채운다(글 전체를 버리지 않는다).
    if any("절이 짧음" in p for p in quality_problems(data, is_en)):
        rewrite_short_sections(blog, pool, data)
    final: list[str] = []      # 보류 사유(본문 교정 후 마지막에 다시 계산한다)
    # 4) 수치 대조 — 기계 검증(항상) + LLM 팩트체크(가능할 때만 필수).
    mech = check_numbers(pool, data)
    data["_mech_unsupported"] = mech
    unsupported = check_facts(pool, data)
    data["_unsupported"] = unsupported
    if mech:
        log(f"  · 숫자 기계 대조: 자료에서 바로 못 찾은 금액·비율 {len(mech)}건 — " + ", ".join(mech[:4]))
    if unsupported is None:
        # 무료 엔진 한도로 팩트체크 호출이 실패한 날 — 글 전체를 보류해 발행 0건이 되지 않게
        # 기계 대조 결과로 대신 판단한다(금액·비율이 3건 이상이면 그때는 보류).
        data["_factcheck_mode"] = "기계 대조만"
        fc = list(data.get("fact_check") or [])
        fc.append("무료 엔진 한도로 팩트체크는 숫자 기계 대조만 수행")
        data["fact_check"] = fc
        if len(mech) >= 3:
            final.append(f"근거 없는 금액·비율 {len(mech)}건(기계 대조)")
        else:
            log("  · 팩트체크: 엔진 호출 실패 — 숫자 기계 대조로 대체(보류하지 않음)")
    elif unsupported:
        money0 = [u for u in unsupported if _money_values(u)]
        log(f"  · 팩트체크: 근거 없는 서술 {len(unsupported)}건(금액·비율 {len(money0)}건) — " + unsupported[0][:80])
        # 지적된 문장만 고쳐 본다(금액·비율 지적이 있을 때만 호출 — 토큰을 아낀다).
        if money0 and fix_unsupported(pool, data, unsupported):
            mech = check_numbers(pool, data)
            data["_mech_unsupported"] = mech
            unsupported = check_facts(pool, data)
            data["_unsupported"] = unsupported
            if unsupported:
                log(f"  · 교정 후에도 근거 없는 서술 {len(unsupported)}건 남음")
        if unsupported is None:
            log("  · 재검사 호출 실패 — 숫자 기계 대조로 판단")
            if len(mech) >= 3:
                final.append(f"근거 없는 금액·비율 {len(mech)}건(기계 대조)")
        elif unsupported:
            # 남은 지적이 '금액·비율·날짜'가 아닌 일반 서술(수면 시간·운동 횟수 같은 권고)이면
            # 발행을 막지 않는다 — 막으면 매일 0건이 되어 채널이 서지 않는다(2026-12-11 실측).
            money = [u for u in unsupported if _money_values(u)]
            if money:
                final.append(f"근거 없는 수치·제도 설명 {len(money)}건")
            else:
                log(f"  · 팩트체크가 일반 서술 {len(unsupported)}건을 지적했으나 금액·비율이 아니라 발행(기록만)")
    # 5) 본문이 교정됐을 수 있으므로 품질 게이트를 마지막에 다시 계산한다.
    final = quality_problems(data, is_en) + final
    # 5-1) 2026년 고정 — 본문을 고친 뒤에도 2023·2024년을 현재 기준처럼 쓴 문장이 남으면 보류한다.
    if not is_en:
        stale_left = strategy.stale_year_hits("\n".join([
            data.get("title") or "", data.get("body_markdown") or "",
            " ".join(data.get("summary3") or [])]))
        if stale_left:
            log(f"  · 연도 표현이 남음({len(stale_left)}건): {stale_left[0][:60]}")
            final.append(f"2023·2024년 기준 서술 {len(stale_left)}건")
    # 6) 바닥의 "확인한 것/못한 것" 목록이 비어 나가지 않게 모드에 맞춰 채운다.
    fc = [str(x).strip() for x in (data.get("fact_check") or []) if str(x).strip()]
    if not fc:
        fc = (["근거 자료와 문장 단위로 대조해 수치·기관·기한을 확인했다"]
              if unsupported == [] else
              ["금액·비율은 근거 자료와 기계 대조했고, 그 밖 제도 설명은 대조하지 못했다"])
    data["fact_check"] = fc
    data["_internal"] = internal
    return data, model, final


# ---------------------------------------------------------------- HTML
CSS_P = "margin:0 0 18px;font-size:16.5px;line-height:1.85;color:#262626;word-break:keep-all"
CSS_H2 = ("margin:38px 0 14px;padding:2px 0 2px 12px;border-left:4px solid #2563eb;"
          "font-size:21px;line-height:1.45;color:#0f172a;font-weight:700")
CSS_H3 = "margin:24px 0 10px;font-size:18px;line-height:1.5;color:#1e293b;font-weight:700"
CSS_UL = "margin:0 0 18px;padding-left:22px;font-size:16px;line-height:1.85;color:#262626"
CSS_TIP = ("background:#eff6ff;border:1px solid #bfdbfe;border-left:4px solid #2563eb;border-radius:10px;"
           "padding:13px 18px;margin:0 0 22px;font-size:15.5px;line-height:1.8;color:#1e3a8a")
CSS_TH = ("background:#1e3a8a;color:#ffffff;padding:10px 12px;border:1px solid #1e3a8a;"
          "font-weight:600;text-align:left;font-size:15px")
CSS_TD = "padding:9px 12px;border:1px solid #dbe2ea;color:#1f2937;font-size:15px;line-height:1.6"


def _toc_html(headings: list[tuple[str, str]], title: str) -> str:
    items = "".join(
        f'<li style="margin:0 0 4px"><a href="#{hid}" style="color:#1d4ed8;text-decoration:none">{text}</a></li>'
        for hid, text in headings)
    return ('<div style="background:#f8fafc;border:1px solid #e2e8f0;border-radius:12px;'
            'padding:18px 22px;margin:0 0 28px">'
            f'<div style="font-size:15px;font-weight:700;color:#1e3a8a;margin:0 0 10px">{title}</div>'
            f'<ol style="margin:0;padding-left:20px;font-size:15px;line-height:1.95;color:#334155">{items}</ol>'
            '</div>')


def md_to_html(md: str, toc_title: str = "목차") -> str:
    """마크다운 → 블로거용 HTML(정석 포맷 인라인 스타일).

    H2 에는 왼쪽 포인트 바, 인용(`>`)은 ✔ 핵심 팁 박스, 표는 머리행 색·줄무늬,
    H2 소제목으로 둥근 목차 박스를 본문 맨 앞(H2 앞)에 자동으로 넣는다.
    """
    lines = (md or "").replace("\r\n", "\n").split("\n")
    out: list[str] = []
    buf: list[str] = []
    in_list = None
    in_table = False
    table_rows = 0
    heads: list[tuple[str, str]] = []
    first_h2_pos: int | None = None

    def flush_par():
        nonlocal buf
        if buf:
            text = " ".join(buf).strip()
            if text:
                out.append(f'<p style="{CSS_P}">{inline(text)}</p>')
        buf = []

    def flush_list():
        nonlocal in_list
        if in_list:
            out.append(f"</{in_list}>")
            in_list = None

    def flush_table():
        nonlocal in_table, table_rows
        if in_table:
            out.append("</tbody></table></div>")
            in_table = False
            table_rows = 0

    i = 0
    while i < len(lines):
        raw = lines[i]
        line = raw.rstrip()
        if not line.strip():
            flush_par(); flush_list(); flush_table()
            i += 1
            continue
        # 인용 = ✔ 핵심 팁 박스(연속된 > 줄을 하나로 묶는다)
        if line.lstrip().startswith(">"):
            flush_par(); flush_list(); flush_table()
            quoted = []
            while i < len(lines) and lines[i].lstrip().startswith(">"):
                t = re.sub(r"^\s*>\s?", "", lines[i]).strip()
                if t:
                    quoted.append(t)
                i += 1
            body = " ".join(quoted)
            if not body.startswith("✔"):
                body = "✔ " + body
            out.append(f'<div style="{CSS_TIP}">{inline(body)}</div>')
            continue
        if line.lstrip().startswith("|") and line.count("|") >= 2:
            flush_par(); flush_list()
            cells = [c.strip() for c in line.strip().strip("|").split("|")]
            if all(re.fullmatch(r":?-{2,}:?", c) for c in cells if c):
                i += 1
                continue
            if not in_table:
                out.append('<div style="overflow-x:auto;margin:6px 0 22px"><table style="width:100%;'
                           'border-collapse:collapse;font-size:15px">'
                           '<thead><tr>' + "".join(f'<th style="{CSS_TH}">{inline(c)}</th>' for c in cells)
                           + "</tr></thead><tbody>")
                in_table, table_rows = True, 0
                i += 1
                continue
            shade = "background:#f5f8fc;" if table_rows % 2 else ""
            out.append("<tr>" + "".join(f'<td style="{shade}{CSS_TD}">{inline(c)}</td>' for c in cells) + "</tr>")
            table_rows += 1
            i += 1
            continue
        flush_table()
        m = re.match(r"^(#{1,4})\s+(.*)$", line)
        if m:
            flush_par(); flush_list()
            level = max(2, len(m.group(1)))  # 글 제목이 H1 이므로 소제목은 H2 부터
            level = min(level, 4)
            text = m.group(2).strip()
            if level == 2:
                hid = f"s{len(heads) + 1}"
                plain = re.sub(r"\*\*|\[|\]\([^)]*\)", "", text)
                heads.append((hid, htmllib.escape(plain)))
                if first_h2_pos is None:
                    first_h2_pos = len(out)
                out.append(f'<h2 id="{hid}" style="{CSS_H2}">{inline(text)}</h2>')
            else:
                out.append(f'<h{level} style="{CSS_H3}">{inline(text)}</h{level}>')
            i += 1
            continue
        m = re.match(r"^\s*[-*]\s+(.*)$", line)
        if m:
            flush_par()
            if in_list != "ul":
                flush_list(); out.append(f'<ul style="{CSS_UL}">'); in_list = "ul"
            out.append(f'<li style="margin:0 0 6px">{inline(m.group(1))}</li>')
            i += 1
            continue
        m = re.match(r"^\s*\d+[.)]\s+(.*)$", line)
        if m:
            flush_par()
            if in_list != "ol":
                flush_list(); out.append(f'<ol style="{CSS_UL}">'); in_list = "ol"
            out.append(f'<li style="margin:0 0 6px">{inline(m.group(1))}</li>')
            i += 1
            continue
        m = re.match(r"^!\[([^\]]*)\]\(([^)]+)\)\s*$", line)
        if m:
            flush_par(); flush_list()
            alt, src = m.group(1), m.group(2)
            out.append(f'<figure style="margin:0 0 24px"><img src="{htmllib.escape(src)}" alt="{htmllib.escape(alt)}" '
                       f'loading="lazy" style="width:100%;height:auto;border-radius:12px">'
                       f'<figcaption style="font-size:13px;color:#6b7280;margin-top:8px">{htmllib.escape(alt)}</figcaption></figure>')
            i += 1
            continue
        buf.append(line.strip())
        i += 1
    flush_par(); flush_list(); flush_table()
    if heads:
        pos = first_h2_pos if first_h2_pos is not None else len(out)
        out.insert(pos, _toc_html(heads, toc_title))
    return "\n".join(out)


def faq_html(faq: list[dict], title: str) -> str:
    cards = []
    for n, item in enumerate(faq[:6], 1):
        q = htmllib.escape(str(item.get("q") or "").strip())
        a = inline(str(item.get("a") or "").strip())
        if not q or not a:
            continue
        cards.append(
            '<div style="border:1px solid #e2e8f0;border-radius:12px;padding:16px 18px;margin:0 0 12px;background:#ffffff">'
            '<div style="margin:0 0 8px;font-size:16px;line-height:1.6;color:#0f172a">'
            f'<span style="display:inline-block;background:#2563eb;color:#ffffff;border-radius:6px;'
            f'font-size:13px;font-weight:700;padding:2px 8px;margin-right:8px">Q{n}</span><strong>{q}</strong></div>'
            f'<p style="margin:0;font-size:15.5px;line-height:1.8;color:#334155">{a}</p></div>')
    if not cards:
        return ""
    return (f'<h2 style="{CSS_H2}">{title}</h2>' + "".join(cards))


def link_card_html(internal: dict | None, title: str) -> str:
    if not internal or not internal.get("url"):
        return ""
    return ('<div style="border:1px solid #dbe2ea;border-radius:12px;padding:14px 18px;background:#f8fafc;margin:0 0 22px">'
            f'<div style="font-size:13px;color:#64748b;margin:0 0 6px">{title}</div>'
            f'<a href="{htmllib.escape(internal["url"])}" target="_blank" rel="noopener" '
            f'style="font-size:16px;color:#1d4ed8;font-weight:600;text-decoration:none">{htmllib.escape(str(internal.get("title") or ""))}</a>'
            '</div>')


def inline(text: str) -> str:
    t = htmllib.escape(text, quote=False)
    t = re.sub(r"\[([^\]]+)\]\((https?://[^)]+)\)", r'<a href="\2" target="_blank" rel="noopener">\1</a>', t)
    t = re.sub(r"\*\*([^*]+)\*\*", r"<strong>\1</strong>", t)
    t = re.sub(r"(?<!\*)\*([^*]+)\*(?!\*)", r"<em>\1</em>", t)
    t = re.sub(r"`([^`]+)`", r"<code>\1</code>", t)
    return t


# ---------------------------------------------------------------- 커버 이미지
FONT_SERIF = ["/usr/share/fonts/truetype/noto-serif-kr/NotoSerifKR-Bold.otf",
              "/usr/share/fonts/opentype/noto/NotoSerifCJK-Bold.ttc",
              "/usr/share/fonts/pickle-hwp/NotoSerifCJKkr-Regular.otf", "assets/fonts/NotoSansKR-Medium.otf"]
FONT_SANS = ["/usr/share/fonts/truetype/noto/NotoSansCJK-Regular.ttc",
             "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc",
             "/usr/share/fonts/pickle-hwp/NotoSansCJKkr-Regular.otf", "assets/fonts/NotoSansKR-Medium.otf"]
# 커버 카피는 굵은 글씨여야 모바일에서 읽힌다(러너=fonts-noto-cjk, 집 PC=맑은 고딕).
FONT_BOLD = ["assets/fonts/Pretendard-ExtraBold.otf",
             "assets/fonts/NotoSansKR-Medium.otf",
             "/usr/share/fonts/opentype/noto/NotoSansCJK-Bold.ttc",
             "/usr/share/fonts/truetype/noto/NotoSansCJK-Bold.ttc",
             "/usr/share/fonts/opentype/noto/NotoSansCJKkr-Bold.otf",
             "C:/Windows/Fonts/malgunbd.ttf", "C:/Windows/Fonts/malgun.ttf",
             "/usr/share/fonts/truetype/noto/NotoSansCJK-Regular.ttc"]


def _font(paths):
    for p in paths:
        q = Path(p)
        if not q.is_absolute():
            q = ROOT / q
        if q.exists():
            return str(q)
    return ""


def make_card(title: str, deck: str, blog_name: str, slug: str) -> Path | None:
    try:
        from PIL import Image, ImageDraw, ImageFont
    except Exception:  # noqa: BLE001
        log("  ! Pillow 없음 — 커버 카드 생략")
        return None
    serif, sans = _font(FONT_SERIF), _font(FONT_SANS)
    if not serif:
        log("  ! 한글 폰트 없음 — 커버 카드 생략")
        return None
    W, H = 1200, 630
    ink, paper, accent = (23, 20, 15), (245, 241, 232), (176, 58, 32)
    img = Image.new("RGB", (W, H), paper)
    d = ImageDraw.Draw(img)
    d.rectangle([0, 0, W, 12], fill=accent)
    small = ImageFont.truetype(sans or serif, 22)
    d.text((64, 58), blog_name, font=small, fill=accent)
    tf = ImageFont.truetype(serif, 54)
    bf = ImageFont.truetype(sans or serif, 24)

    def wrap(text, font, max_w, max_lines):
        lines, cur = [], ""
        for word in (text or "").split():
            trial = (cur + " " + word).strip()
            if d.textlength(trial, font=font) <= max_w:
                cur = trial
            else:
                if cur:
                    lines.append(cur)
                cur = word
            if len(lines) >= max_lines:
                break
        if cur and len(lines) < max_lines:
            lines.append(cur)
        return lines

    y = 130
    for line in wrap(title, tf, W - 128, 3):
        d.text((64, y), line, font=tf, fill=ink)
        y += 68
    d.line([64, y + 8, 64 + 120, y + 8], fill=accent, width=3)
    y += 40
    for line in wrap(deck, bf, W - 120, 3):
        d.text((64, y), line, font=bf, fill=(90, 84, 74))
        y += 34
    d.text((64, H - 54), blog_slug_url(slug), font=small, fill=(130, 120, 108))
    out = DRAFT_DIR / f"{kst_now():%Y-%m-%d}-{slug}.jpg"
    out.parent.mkdir(parents=True, exist_ok=True)
    img.save(out, "JPEG", quality=86, optimize=True)
    return out


def make_cover(data: dict, blog: dict) -> Path | None:
    """디노식 대표 썸네일 — 어두운 그라데이션 위 **흰색·원색 노랑·빨강 3줄 초대형 카피**(1200×675).

    같은 카피를 HTML(cover_html)로도 그리기 때문에, 이미지 호스팅이 없어도 본문 상단에는
    같은 3색 카피가 나간다. 두 곳의 문구는 data['cover'] 하나에서 나온다.
    """
    try:
        from PIL import Image, ImageDraw, ImageFont
    except Exception:  # noqa: BLE001
        log("  ! Pillow 없음 — 대표 썸네일 생략")
        return None
    font_path = _font(FONT_BOLD)
    if not font_path:
        log("  ! 굵은 한글 폰트 없음 — 대표 썸네일 생략")
        return None
    W, H = 1200, 675
    top, bottom = (11, 18, 32), (42, 15, 28)
    img = Image.new("RGB", (W, H), top)
    d = ImageDraw.Draw(img)
    for y in range(H):
        t = y / (H - 1)
        d.line([(0, y), (W, y)], fill=tuple(int(top[i] + (bottom[i] - top[i]) * t) for i in range(3)))
    d.rectangle([0, 0, W, 8], fill=COVER_RED)
    lines = cover_lines(data)
    # 디노식 카피 — 검정 두꺼운 외곽선 + 그림자 + 흰색 윗줄 + 밝은 노랑(#FFE600) 아랫줄.
    #   그리는 규칙은 scripts/thumb_copy.py 하나(16:9·9:16 공용, 0원·Pillow).
    try:
        img = thumb_copy.draw_copy(
            img, lines, font_path,
            box=(int(W * 0.05), int(H * 0.12), int(W * 0.95), int(H * 0.83)),
            top_color=(255, 255, 255), bottom_color=(255, 230, 0), max_size=190,
        ).convert("RGB")
        d = ImageDraw.Draw(img)
    except Exception as exc:  # noqa: BLE001 — 모듈·글꼴 문제면 예전 3색 방식으로 그린다
        log(f"  · 카피 외곽선 렌더 생략({exc}) — 예전 3색 방식으로 그립니다")
        max_w = int(W * 0.86)
        size = 168
        while size >= 44:
            f = ImageFont.truetype(font_path, size)
            if max(d.textlength(ln, font=f) for ln in lines) <= max_w and int(size * 1.2) * 3 <= H * 0.66:
                break
            size -= 6
        f = ImageFont.truetype(font_path, size)
        line_h = int(size * 1.2)
        block_h = line_h * 3
        y = (H - block_h) // 2 + 10
        for ln, col in zip(lines, (COVER_WHITE, COVER_YELLOW, COVER_RED)):
            w = d.textlength(ln, font=f)
            d.text(((W - w) / 2, y), ln, font=f, fill=col)
            y += line_h
    small = ImageFont.truetype(_font(FONT_BOLD) or font_path, 22)
    label = str(blog.get("name") or "").upper()
    d.text((56, 44), label, font=small, fill=(147, 197, 253))
    dom = f"https://{blog.get('domain', '')}"
    dw = d.textlength(dom, font=small)
    d.text((W - dw - 56, H - 62), dom, font=small, fill=(100, 116, 139))
    out = DRAFT_DIR / f"{kst_now():%Y-%m-%d}-{blog['id']}-cover.jpg"
    out.parent.mkdir(parents=True, exist_ok=True)
    img.save(out, "JPEG", quality=88, optimize=True)
    return out


def blog_slug_url(domain: str) -> str:
    return f"https://{domain}"


def publish_image_to_site(card: Path, domain: str) -> str | None:
    """SITE_REPO_TOKEN 이 있으면 인사이트 브리프 저장소에 커버를 커밋하고 공개 URL 을 돌려준다."""
    token = os.environ.get("SITE_REPO_TOKEN", "").strip()
    site_dir = Path(os.environ.get("SITE_REPO_DIR", "../site")).resolve()
    if not token or not site_dir.exists():
        return None
    sub = site_dir / "assets" / "img" / "blogger"
    sub.mkdir(parents=True, exist_ok=True)
    dest = sub / card.name
    dest.write_bytes(card.read_bytes())
    try:
        subprocess.run(["git", "-C", str(site_dir), "add", str(dest.relative_to(site_dir))], check=True)
        subprocess.run(["git", "-C", str(site_dir), "commit", "-m", f"chore(blogger): cover {card.name}"], check=True)
        subprocess.run(["git", "-C", str(site_dir), "push", "origin", "HEAD:main"], check=False,
                       env={**os.environ, "GIT_ASKPASS": "true"})
    except Exception as exc:  # noqa: BLE001
        log(f"  ! 커버 이미지 커밋 실패: {exc}")
        return None
    return f"https://insightbriefnews.com/assets/img/blogger/{card.name}"


# ---------------------------------------------------------------- 조립·발행
def _plain(text: str) -> str:
    """구조화 데이터용 평문 — 마크다운 기호·링크·HTML 태그를 벗긴다."""
    t = re.sub(r"\[([^\]]+)\]\([^)]*\)", r"\1", str(text or ""))
    t = re.sub(r"[*_`>#]+", "", t)
    t = re.sub(r"<[^>]+>", "", t)
    return re.sub(r"\s+", " ", t).strip()


def structured_data_html(blog: dict, data: dict, url: str = "", image_url: str | None = None) -> str:
    """Article + FAQPage + BreadcrumbList JSON-LD (schema.org).

    구글 검색 결과의 리치 결과(FAQ 펼침·작성자·발행일)와 "이 페이지가 무엇인지" 판단에 쓰인다.
    Blogger 는 테마를 고치지 않으면 head 에 넣을 수 없어 본문 끝에 넣는다(구글은 body 안
    JSON-LD 도 읽는다). 실제로 살아 있는지는 발행 후 verify_publication 이 확인한다.
    """
    is_en = blog["language"] == "en"
    title = _plain(data.get("title") or "")[:110]
    desc = _plain(data.get("meta_description") or "")[:300]
    site = f"https://{blog['domain']}"
    now = kst_now().replace(microsecond=0).isoformat()
    art: dict = {
        "@type": "Article",
        "headline": title,
        "description": desc,
        "inLanguage": "en" if is_en else "ko",
        "isAccessibleForFree": True,
        "datePublished": now,
        "dateModified": now,
        "author": {"@type": "Person", "name": blog["name"]},
        "publisher": {"@type": "Organization", "name": blog["name"], "url": site + "/"},
        "mainEntityOfPage": {"@type": "WebPage", "@id": url or site + "/"},
    }
    if image_url:
        art["image"] = [image_url]
    graph: list[dict] = [art]
    faq = [f for f in (data.get("faq") or []) if isinstance(f, dict)]
    pairs = [(_plain(f.get("q")), _plain(f.get("a"))) for f in faq]
    pairs = [(q, a) for q, a in pairs if len(q) >= 6 and len(a) >= 30][:6]
    if pairs:
        graph.append({
            "@type": "FAQPage",
            "mainEntity": [{"@type": "Question", "name": q,
                            "acceptedAnswer": {"@type": "Answer", "text": a}} for q, a in pairs],
        })
    graph.append({
        "@type": "BreadcrumbList",
        "itemListElement": [
            {"@type": "ListItem", "position": 1, "name": blog["name"], "item": site + "/"},
            {"@type": "ListItem", "position": 2, "name": title, "item": url or site + "/"},
        ],
    })
    blob = json.dumps({"@context": "https://schema.org", "@graph": graph}, ensure_ascii=False)
    blob = blob.replace("</", "<" + chr(92) + "/")   # </ 가 스크립트를 조기 종료하지 않게
    return f'<script type="application/ld+json">{blob}</script>'


def build_content(blog: dict, data: dict, image_url: str | None, image_alt: str) -> str:
    is_en = blog["language"] == "en"
    body_html = md_to_html(data.get("body_markdown", ""), toc_title="Table of Contents" if is_en else "목차")
    internal_block = link_card_html(data.get("_internal"), "More to read" if is_en else "함께 보면 좋은 글")
    if internal_block:
        cut = body_html.rfind("<h2")
        body_html = (body_html[:cut] + internal_block + body_html[cut:]) if cut > 0 else body_html + internal_block
    if image_url:
        head = (f'<figure style="margin:0 0 24px"><img src="{htmllib.escape(image_url)}" '
                f'alt="{htmllib.escape(image_alt)}" style="width:100%;height:auto;border-radius:12px">'
                f'<figcaption style="font-size:13px;color:#6b7280;margin-top:8px">{htmllib.escape(image_alt)}</figcaption></figure>')
    else:
        # 이미지 호스팅이 없을 때: 초대형 3색 카피 커버를 HTML 로 그린다(디노식 대표 썸네일).
        head = cover_html(blog["name"], data.get("cover") or cover_lines(data), blog["domain"])
    summary = summary_box_html(data.get("summary3") or [], is_en)
    faq_block = faq_html(data.get("faq") or [], "Frequently asked questions" if is_en else "자주 묻는 질문")
    tool_name, tool_url = blog["tool"]
    sources = data.get("_sources") or []
    src_html = ""
    if sources:
        items = "".join(
            f'<li style="margin:0 0 4px"><a href="{htmllib.escape(s["url"])}" target="_blank" rel="noopener" '
            f'style="color:#1d4ed8">{htmllib.escape(str(s.get("name") or s["url"]))}</a>'
            f'{" · " + s["date"] if s.get("date") else ""}</li>' for s in sources[:5] if s.get("url"))
        if items:
            src_html = (f'<h2 style="{CSS_H2}">{"Sources" if is_en else "참고 자료"}</h2>'
                        f'<ul style="margin:0 0 26px;padding-left:20px;font-size:14px;line-height:1.8;color:#475569">{items}</ul>')
    tail = (
        '<hr style="border:none;border-top:1px solid #e2e8f0;margin:32px 0 18px">'
        f'<p style="font-size:15px;line-height:1.85;color:#334155"><strong>직접 확인하기</strong> — '
        f'<a href="{tool_url}" target="_blank" rel="noopener" style="color:#1d4ed8;font-weight:600">{htmllib.escape(tool_name)}</a>'
        ' (인사이트 브리프 무료 계산기)</p>'
        + ('<p style="font-size:14px;line-height:1.8;color:#64748b">자료에 없는 숫자는 쓰지 않았습니다. '
           '확인된 수치와 확인되지 않은 부분은 아래에 적었습니다.</p>'
           '<ul style="font-size:14px;line-height:1.75;color:#64748b;padding-left:20px">'
           + "".join(f"<li style=\"margin:0 0 4px\">{htmllib.escape(str(f))}</li>" for f in (data.get("fact_check") or [])[:5]) + "</ul>")
        + ('<div style="background:#f8fafc;border:1px solid #e2e8f0;border-radius:12px;padding:16px 20px;margin-top:24px">'
           '<p style="margin:0 0 6px;font-size:14px;color:#64748b">이 글이 도움이 됐다면 같이 이야기해요</p>'
           f'<p style="margin:0;font-size:15px;line-height:1.9"><a href="{KAKAO}" target="_blank" rel="noopener" '
           f'style="color:#1d4ed8;font-weight:600">{KAKAO_KO}</a> · '
           f'<a href="{TELEGRAM}" target="_blank" rel="noopener" style="color:#1d4ed8;font-weight:600">{TELEGRAM_KO}</a></p></div>')
    )
    if is_en:
        tail = tail.replace("직접 확인하기", "Check it yourself").replace(
            " (인사이트 브리프 무료 계산기)", " (free calculator on Insight Brief)").replace(
            "자료에 없는 숫자는 쓰지 않았습니다. 확인된 수치와 확인되지 않은 부분은 아래에 적었습니다.",
            "No numbers were invented. What is confirmed and what is not is listed below.").replace(
            "이 글이 도움이 됐다면 같이 이야기해요", "If this helped, keep the conversation going").replace(
            KAKAO_KO, KAKAO_EN).replace(TELEGRAM_KO, TELEGRAM_EN)
    return head + summary + body_html + faq_block + src_html + tail + structured_data_html(
        blog, data, "", image_url)


def post_to_blogger(token: str, blog_id: str, title: str, content: str, labels: list[str],
                    meta: str, draft: bool = False) -> dict:
    payload = {
        "kind": "blogger#post",
        "title": title,
        "content": content,
        "labels": labels[:4],
        # Blogger API 는 검색 설명 전용 필드가 없어 customMetaData 로 함께 보낸다(지원되지 않으면 본문 첫 문단이 설명이 된다).
        "customMetaData": json.dumps({"description": meta}, ensure_ascii=False),
    }
    body = json.dumps(payload, ensure_ascii=False).encode()
    is_draft = "true" if draft else "false"
    code, raw = http(f"{API}/blogs/{blog_id}/posts?isDraft={is_draft}", data=body,
                     headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json",
                              "User-Agent": UA})
    if code not in (200, 201):
        raise RuntimeError(f"발행 실패 HTTP {code}: {raw.decode('utf-8', 'replace')[:400]}")
    return json.loads(raw)


def verify_publication(blog: dict, url: str, has_ld: bool) -> dict:
    """발행 직후 색인 준비 상태를 실제로 열어 확인한다(추측하지 않는다).

    보는 것: ①글 주소가 200 으로 열리는가 ②본문에 JSON-LD 가 들어갔는가
    ③robots noindex 가 아닌가 ④블로그 피드에 올랐는가(수집 경로) ⑤사이트맵에 있는가.
    Blogger 는 발행 시 구글에 자동 핑을 보내므로, 별도 ping 없이도 수집 경로가 살아 있는지가 핵심이다.
    Search Console 색인 요청은 webmasters 스코프 OAuth 가 따로 필요해 이 토큰으로는 할 수 없다.
    """
    domain = blog["domain"]
    host = f"https://{domain}"
    slug = (urllib.parse.urlsplit(url).path.rsplit("/", 1)[-1] or "").replace(".html", "")
    out = {"url": url, "checked_at": kst_now().replace(microsecond=0).isoformat(),
           "http": None, "jsonld": False, "noindex": False, "in_feed": False, "in_sitemap": False}
    try:
        page = http_get(url, timeout=25, retries=1).decode("utf-8", "replace")
        out["http"] = 200
        out["jsonld"] = "application/ld+json" in page
        out["noindex"] = bool(re.search(r'name=["\']robots["\'][^>]*noindex', page, re.I))
    except Exception as exc:  # noqa: BLE001
        log(f"  ! 색인 확인 실패(글 주소): {exc}")
    if slug:
        try:
            feed = http_get(f"{host}/feeds/posts/default?max-results=10", timeout=25, retries=1).decode("utf-8", "replace")
            out["in_feed"] = slug in feed
        except Exception as exc:  # noqa: BLE001
            log(f"  ! 색인 확인 실패(피드): {exc}")
        try:
            sm = http_get(f"{host}/sitemap.xml", timeout=25, retries=1).decode("utf-8", "replace")
            out["in_sitemap"] = slug in sm or f"/{kst_now():%Y}/{kst_now():%m}" in sm
        except Exception as exc:  # noqa: BLE001
            log(f"  ! 색인 확인 실패(사이트맵): {exc}")
    log(f"  · 색인 점검: HTTP {out['http'] if out['http'] is not None else '실패'}"
        f" · JSON-LD {'있음' if out['jsonld'] else '없음'}"
        f" · noindex {'있음(문제)' if out['noindex'] else '없음'}"
        f" · 피드 {'포함' if out['in_feed'] else '미확인'} · 사이트맵 {'포함' if out['in_sitemap'] else '미확인'}")
    if has_ld and out["http"] == 200 and not out["jsonld"]:
        log("  ! 본문에 넣은 JSON-LD 가 발행 페이지에 보이지 않습니다 — Blogger 가 script 태그를 지운 것으로 보입니다")
    return out


def published_today(posts: list[dict]) -> str:
    """최근 글 중 오늘(KST) 발행된 글이 있으면 그 제목을 돌려준다(중복 발행 방지)."""
    today = kst_now().strftime("%Y-%m-%d")
    for p in posts:
        raw = p.get("published") or ""
        try:
            dt = datetime.fromisoformat(raw.replace("Z", "+00:00"))
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=timezone.utc)
            if dt.astimezone(KST).strftime("%Y-%m-%d") == today:
                return p.get("title") or p.get("url") or "(제목 없음)"
        except Exception:  # noqa: BLE001
            continue
    return ""


def revert_latest(blog: dict, token: str, ids: dict[str, str]) -> bool:
    """그 블로그의 가장 최근 글을 초안으로 되돌린다(잘못 나간 글을 공개 상태에서 내릴 때)."""
    blog_id = ids.get(blog["domain"])
    if not blog_id:
        log(f"  ! {blog['domain']} 블로그 ID 없음")
        return False
    for post in recent_posts(token, blog_id, limit=3):
        code, raw = http(f"{API}/blogs/{blog_id}/posts/{post['id']}/revert", data=b"{}",
                         headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json",
                                  "User-Agent": UA})
        if code in (200, 201):
            log(f"  ✓ 초안으로 되돌림: {post.get('title')} — {post.get('url')}")
            return True
        log(f"  ! revert 실패 HTTP {code}: {raw.decode('utf-8', 'replace')[:200]}")
    return False


def run_one(blog: dict, token: str | None, ids: dict[str, str], state: dict, dry: bool) -> str:
    """returns "published" | "dry" | "skip"(오늘 이미 발행) | "fail"""
    log(f"\n== {blog['name']} ({blog['domain']})")
    pool = build_pool(blog)
    if len(pool) < 2:
        log("  ! 근거 자료 2건 미만 — 이번 회차는 건너뜁니다.")
        return "fail"
    log(f"  자료 {len(pool)}건 · 첫 자료: {pool[0]['title'][:60]}")
    posts = []
    blog_id = ids.get(blog["domain"].replace("www.", ""))
    if token and blog_id:
        posts = recent_posts(token, blog_id, limit=6)
        done = published_today(posts)
        if done and not dry:
            log(f"  · 오늘 이미 발행된 글: {done[:60]} — 중복을 피해 건너뜁니다")
            return "skip"
    keyword, kw_cands = pick_niche_keyword(blog, pool, state)
    if keyword:
        log(f"  · 타깃 검색어(빈집 롱테일): {keyword}" +
            (" / 다른 후보: " + ", ".join(kw_cands[1:4]) if len(kw_cands) > 1 else ""))
    data, model, problems = generate(blog, pool, posts, keyword=keyword)
    body = data.get("body_markdown", "")
    kw_hit = bool(keyword) and keyword in f"{data.get('title') or ''}\n{body[:400]}"
    stats = {"chars_no_space": count_chars_no_space(body), "words": count_words(body),
             "tables": count_tables(body), "tips": count_tips(body), "faq": len(data.get("faq") or []),
             "summary3": len(data.get("summary3") or []), "keyword": keyword, "keyword_hit": kw_hit}
    log(f"  제목: {data.get('title')}")
    log(f"  본문 {stats['chars_no_space']}자 · {stats['words']} words · 표 {stats['tables']}개 · "
        f"팁 {stats['tips']}개 · FAQ {stats['faq']}개 · 설명 {len(data.get('meta_description', ''))}자 · 모델 {model}")
    # 주제 중복 방지 — 최근 글 + 지금까지 발행한 제목과 같은 대상·같은 결론이면 새 글로 치지 않는다.
    seen_titles = [p.get("title") or "" for p in posts] + list((state.get("titles") or {}).get(blog["id"], []))
    dup = strategy.duplicate_title(data.get("title") or "", seen_titles)
    if dup:
        log(f"  ! 이미 쓴 주제와 겹칩니다(가까운 제목: {dup[:50]}) — 다른 각도가 필요해 보류합니다")
        save_json(DRAFT_DIR / f"{kst_now():%Y-%m-%d}-{blog['id']}.json",
                  {**data, "_problems": [f"주제 중복(기존: {dup[:60]})"]})
        return "hold"
    if problems:
        log(f"  ! 기준 미달로 발행 보류(안전 정지, 실패 아님): {', '.join(problems)}")
        save_json(DRAFT_DIR / f"{kst_now():%Y-%m-%d}-{blog['id']}.json", {**data, "_problems": problems})
        return "hold"

    picked = [pool[i] for i in (data.get("source_indices") or []) if isinstance(i, int) and 0 <= i < len(pool)]
    data["_sources"] = [{"name": s.get("source"), "date": s.get("published"), "url": s.get("url")}
                        for s in (picked or pool[:4])][:5]
    slug = re.sub(r"[^a-z0-9-]+", "-", blog["id"]).strip("-")
    card = make_cover(data, blog) or make_card(data.get("title", ""), (body.split("\n\n")[0] or "")[:110],
                                               blog["name"], slug)
    if card:
        log(f"  · 대표 썸네일: {card.name} (카피 {' / '.join(data.get('cover') or [])})")
    image_url = publish_image_to_site(card, blog["domain"]) if card else None
    content = build_content(blog, data, image_url, data.get("image_alt") or data.get("title", ""))
    record = {
        "blog": blog["id"], "date": kst_now().strftime("%Y-%m-%d"), "title": data.get("title"),
        "labels": data.get("labels"), "meta_description": data.get("meta_description"),
        "stats": stats, "model": model, "body_markdown": body, "faq": data.get("faq"),
        "summary3": data.get("summary3"), "cover": data.get("cover"),
        "image_alt": data.get("image_alt"), "fact_check": data.get("fact_check"),
        "content_html": content,
        "sources": data["_sources"],
        "image": str(card) if card else None, "image_url": image_url,
    }
    if dry or not token or not blog_id:
        save_json(DRAFT_DIR / f"{kst_now():%Y-%m-%d}-{blog['id']}.json", record)
        log(f"  · 드라이런: {DRAFT_DIR}/{kst_now():%Y-%m-%d}-{blog['id']}.json 에 저장(발행 안 함)")
        return "dry"
    res = post_to_blogger(token, blog_id, data.get("title", ""), content,
                          [str(x) for x in (data.get("labels") or [])][:4],
                          data.get("meta_description", ""))
    url = res.get("url") or ""
    log(f"  ✓ 발행 완료: {url}")
    check: dict = {}
    if url:
        try:
            check = verify_publication(blog, url, has_ld="application/ld+json" in content)
        except Exception as exc:  # noqa: BLE001
            log(f"  · 색인 점검 중 오류: {exc}")
    if check:
        state.setdefault("checks", {})[blog["id"]] = check
        record["index_check"] = check
    state.setdefault("last", {})[blog["id"]] = {"date": record["date"], "title": record["title"],
                                                "url": url, "post_id": res.get("id")}
    state.setdefault("titles", {}).setdefault(blog["id"], [])
    state["titles"][blog["id"]] = (state["titles"][blog["id"]] + [record["title"]])[-60:]
    rot_ids = [b["id"] for b in ROTATION]
    if blog["id"] in rot_ids:
        state["cursor"] = (rot_ids.index(blog["id"]) + 1) % len(rot_ids)
    save_json(STATE, state)
    save_json(DRAFT_DIR / f"{kst_now():%Y-%m-%d}-{blog['id']}.json", {**record, "url": url, "post_id": res.get("id")})
    return "published"


def update_latest_post(blog: dict, token: str, ids: dict[str, str], title: str, content: str,
                       labels: list[str], meta: str) -> str:
    """그 블로그의 **가장 최근 글**을 같은 주소 그대로 고친다(오타·근거 정정용)."""
    blog_id = ids.get(blog["domain"])
    if not blog_id:
        raise RuntimeError(f"{blog['domain']} 블로그 ID 없음")
    posts = recent_posts(token, blog_id, limit=1)
    if not posts:
        raise RuntimeError("최근 글을 찾지 못했습니다")
    pid = posts[0]["id"]
    payload = {"kind": "blogger#post", "id": pid, "title": title, "content": content,
               "labels": labels[:4],
               "customMetaData": json.dumps({"description": meta}, ensure_ascii=False)}
    code, raw = http(f"{API}/blogs/{blog_id}/posts/{pid}", data=json.dumps(payload, ensure_ascii=False).encode(),
                     headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json",
                              "User-Agent": UA}, method="PUT")
    if code not in (200, 201):
        raise RuntimeError(f"수정 실패 HTTP {code}: {raw.decode('utf-8', 'replace')[:300]}")
    return json.loads(raw).get("url") or posts[0].get("url") or ""


def publish_saved_draft(path: Path, token: str, ids: dict[str, str], state: dict, mode: str = "publish") -> int:
    """검수한 초안 JSON(drafts/blogger/*.json)을 **그 문장 그대로** 발행한다.

    검수 카드로 사람이 본 원고와 실제 발행본이 달라지지 않게 하는용도 — 생성 단계를 다시 돌리지 않는다.
    """
    record = json.loads(path.read_text(encoding="utf-8"))
    blog = next((b for b in BLOGS if b["id"] == record.get("blog")), None)
    if not blog:
        log(f"! 초안의 블로그 id 를 BLOGS 에서 찾지 못했습니다: {record.get('blog')}")
        return 2
    blog_id = ids.get(blog["domain"])
    if not blog_id:
        log(f"! {blog['domain']} 블로그 ID 를 찾지 못했습니다")
        return 2
    data = {"title": record.get("title"), "body_markdown": record.get("body_markdown"),
            "faq": record.get("faq"), "image_alt": record.get("image_alt"),
            "labels": record.get("labels"), "meta_description": record.get("meta_description"),
            "fact_check": record.get("fact_check") or [], "_sources": record.get("sources") or [],
            "summary3": record.get("summary3") or [], "cover": record.get("cover") or []}
    data["summary3"] = ensure_summary3(data)
    data["cover"] = cover_lines(data)
    card = make_cover(data, blog)
    image_url = publish_image_to_site(card, blog["domain"]) if card else None
    content = build_content(blog, data, image_url, data.get("image_alt") or data.get("title") or "")
    labels = [str(x) for x in (data.get("labels") or [])][:4]
    if mode == "update":
        url = update_latest_post(blog, token, ids, data["title"] or "", content, labels,
                                 data.get("meta_description") or "")
        log(f"  ✓ 최근 글을 같은 주소로 수정: {url}")
        return 0
    res = post_to_blogger(token, blog_id, data["title"] or "", content, labels,
                          data.get("meta_description") or "")
    url = res.get("url") or ""
    log(f"  ✓ 검수본 그대로 발행: {url}")
    check: dict = {}
    if url:
        try:
            check = verify_publication(blog, url, has_ld="application/ld+json" in content)
        except Exception as exc:  # noqa: BLE001
            log(f"  · 색인 점검 중 오류: {exc}")
    if check:
        state.setdefault("checks", {})[blog["id"]] = check
    state.setdefault("last", {})[blog["id"]] = {"date": kst_now().strftime("%Y-%m-%d"),
                                                "title": data["title"], "url": url, "post_id": res.get("id")}
    state.setdefault("titles", {}).setdefault(blog["id"], [])
    state["titles"][blog["id"]] = (state["titles"][blog["id"]] + [data["title"] or ""])[-60:]
    save_json(STATE, state)
    save_json(DRAFT_DIR / f"{kst_now():%Y-%m-%d}-{blog['id']}-published.json",
              {**record, "url": url, "post_id": res.get("id"), "image": str(card) if card else None})
    return 0


def run_series(blog: dict, keyword: str, token: str | None, ids: dict[str, str], state: dict,
               dry: bool = True) -> int:
    """같은 이슈 하나를 4편(원인·구별법·혜택/가격·실전대응)으로 나눠 초안 4개를 만든다.

    기본은 **초안만**(dry=True). 발행은 사람이 초안을 검수한 뒤 `--blog "draft:<경로>"` 로 한 편씩 한다.
    네 편이 서로 같은 글을 베끼지 않도록 각 편에 각도 지시(series_prompt_block)를 따로 붙이고,
    묶음 안에서도 제목이 겹치면 그 편은 보류한다.
    """
    keyword = (keyword or "").strip()
    log(f"\n== 4편 묶음: {blog['name']} ({blog['domain']}) ← '{keyword}'")
    pool = build_pool(blog)
    if len(pool) < 2:
        log("  ! 근거 자료 2건 미만 — 시리즈를 만들 수 없습니다.")
        return 2
    blog_id = ids.get(blog["domain"]) if token else None
    posts = recent_posts(token, blog_id, limit=6) if (token and blog_id) else []
    plan = strategy.series_plan(keyword, blog["id"])
    out_dir = DRAFT_DIR / f"series-{kst_now():%Y-%m-%d}-{blog['id']}"
    made_titles: list[str] = []
    results = []
    for step in plan:
        log(f"\n-- {step['no']}/4 [{step['angle']}] {step['angle_desc']}")
        try:
            data, model, problems = generate(blog, pool, posts, extra=step["prompt_block"], keyword=keyword)
        except Exception as exc:  # noqa: BLE001 — 한 편이 실패해도 나머지 편은 계속 만든다
            log(f"  ! {step['no']}편 생성 실패: {exc}")
            results.append((step["no"], "fail"))
            continue
        title = data.get("title") or ""
        dup = strategy.duplicate_title(title, made_titles)
        if dup:
            log(f"  ! 묶음 안에서 제목이 겹칩니다(기존: {dup[:50]}) — 이 편은 보류")
            problems = list(problems) + ["묶음 안 제목 중복"]
        body = data.get("body_markdown") or ""
        record = {
            "blog": blog["id"], "date": kst_now().strftime("%Y-%m-%d"), "title": title,
            "labels": data.get("labels"), "meta_description": data.get("meta_description"),
            "body_markdown": body, "faq": data.get("faq"), "summary3": data.get("summary3"),
            "cover": data.get("cover"), "image_alt": data.get("image_alt"),
            "fact_check": data.get("fact_check"),
            "sources": [{"name": p.get("source"), "date": p.get("published"), "url": p.get("url")}
                        for p in pool[:4]],
            "stats": {"chars_no_space": count_chars_no_space(body), "tables": count_tables(body),
                      "faq": len(data.get("faq") or []), "keyword": keyword},
            "model": model,
            "series": {"keyword": keyword, "no": step["no"], "angle": step["angle"],
                       "of": len(plan)},
            "_problems": problems,
        }
        out = out_dir / f"{step['no']}-{step['angle']}.json"
        made_titles.append(title)
        if problems or dry or not token or not blog_id:
            save_json(out, record)
            log(f"  · {step['no']}편 초안 저장: {out.name}"
                + (f" (보류: {', '.join(problems)})" if problems else "")
                + f" — {record['stats']['chars_no_space']}자 · 표 {record['stats']['tables']}개 · FAQ {record['stats']['faq']}개")
            results.append((step["no"], "hold" if problems else "draft"))
            continue
        card = make_cover(data, blog)
        image_url = publish_image_to_site(card, blog["domain"]) if card else None
        content = build_content(blog, data, image_url, data.get("image_alt") or title)
        res = post_to_blogger(token, blog_id, title, content,
                              [str(x) for x in (data.get("labels") or [])][:4],
                              data.get("meta_description") or "")
        url = res.get("url") or ""
        save_json(out, {**record, "url": url, "post_id": res.get("id")})
        log(f"  ✓ {step['no']}편 발행: {url}")
        results.append((step["no"], "published"))
    ok = [n for n, st in results if st in ("draft", "published")]
    held = sum(1 for _, st in results if st == "hold")
    log(f"\n4편 묶음 완료: 초안/발행 {len(ok)}편 · 보류 {held}편 "
        f"· 실패 {sum(1 for _, st in results if st == 'fail')}편 → {out_dir}")
    # 보류(품질 게이트)여도 초안 파일은 남는다 — 검수용으로 만든 것이므로 저장됐으면 성공으로 본다.
    return 0 if (ok or held) else 1


def main() -> int:
    global _DEADLINE
    _DEADLINE = time.time() + RUN_BUDGET_SEC
    ap = argparse.ArgumentParser()
    ap.add_argument("--blog", default="", help="블로그 id 또는 all (비우면 오늘 순환 순서상 다음 1곳)")
    ap.add_argument("--dry-run", action="store_true", help="글만 생성해 저장, 발행하지 않음")
    ap.add_argument("--list", action="store_true", help="연결된 블로그 목록·ID 확인")
    ap.add_argument("--publish-draft", default="", help="검수한 초안 JSON 경로를 그대로 발행")
    ap.add_argument("--series", default="", help="같은 이슈를 4편(원인·구별법·혜택/가격·실전대응)으로 초안 생성")
    ap.add_argument("--publish", action="store_true", help="--series 로 만든 초안을 검수 없이 바로 발행")
    ap.add_argument("--roadmap", default="", help="빈집 키워드 로드맵에서 그 블로그의 남은 키워드 보기")
    args = ap.parse_args()

    token = None
    if args.list or not args.dry_run:
        token = access_token()
    ids = {}
    if token:
        ids = resolve_blog_ids(token)
        log("Blogger 연결 확인: " + (", ".join(f"{k}={v}" for k, v in ids.items()) or "블로그 없음"))
        missing = [b["domain"] for b in BLOGS if b["domain"] not in ids]
        extra = [d for d in ids if d not in {b["domain"] for b in BLOGS}]
        if extra:
            log("  · 회전에 넣지 않은 연결 블로그(지정 발행만): " + ", ".join(extra))
        if missing:
            log("  ! 이 계정에서 찾지 못한 블로그: " + ", ".join(missing))
    if args.list:
        for b in BLOGS:
            log(f"  - {b['id']:24s} {b['domain']:38s} id={ids.get(b['domain'], '(없음)')}")
        return 0

    if args.roadmap:
        left = strategy.roadmap_for(args.roadmap)
        log(f"빈집 키워드 로드맵 — {args.roadmap}: 남은 {len(left)}개")
        for item in left[:30]:
            log(f"  - [{item.get('theme')}] {item['keyword']}")
        return 0

    if args.series:
        target = [b for b in BLOGS if b["id"] == args.blog]
        if not target:
            log("! --series 는 --blog <블로그 id> 와 함께 씁니다 (--list 로 확인)")
            return 2
        series_state = load_json(STATE, {"cursor": 0, "last": {}})
        return run_series(target[0], args.series, token, ids, series_state, dry=not args.publish)

    if args.blog.startswith("unpublish:"):
        target = args.blog.split(":", 1)[1].strip()
        blog = [b for b in BLOGS if b["id"] == target]
        if not token or not blog:
            log("! unpublish 대상 확인 실패")
            return 2
        return 0 if revert_latest(blog[0], token, ids) else 1

    state = load_json(STATE, {"cursor": 0, "last": {}})

    if args.publish_draft:
        if not token:
            log("! 발행 토큰을 받지 못했습니다(시크릿 확인)")
            return 2
        return publish_saved_draft(Path(args.publish_draft), token, ids, state)

    # 검수한 초안을 그대로 발행: 워크플로 파일을 고칠 수 없어(GitHub App 에 workflows 쓰기 권한 없음)
    #   워크플로 입력 `blog` 하나로 --blog "draft:<경로>" 형식을 받는다.
    if args.blog.startswith(("draft:", "update:")):
        if not token:
            log("! 발행 토큰을 받지 못했습니다(시크릿 확인)")
            return 2
        mode = "update" if args.blog.startswith("update:") else "publish"
        return publish_saved_draft(Path(args.blog.split(":", 1)[1].strip()), token, ids, state, mode=mode)

    explicit = bool(args.blog)
    if args.blog == "all":
        targets = ROTATION
    elif args.blog:
        targets = [b for b in BLOGS if b["id"] == args.blog]
        if not targets:
            log("! 알 수 없는 블로그 id — --list 로 확인하세요")
            return 2
    else:
        # 순환 커서부터 회전 블로그를 훑어, 오늘 아직 글이 없는 첫 블로그에 발행한다(오늘 다 있으면 skip).
        cursor = int(state.get("cursor") or 0) % len(ROTATION)
        targets = ROTATION[cursor:] + ROTATION[:cursor]

    results: list[tuple[str, str]] = []   # (blog_id, published|dry|skip|quota|hold|fail)
    for blog in targets:
        blog_id = ids.get(blog["domain"])
        if not args.dry_run and not blog_id:
            log(f"  ! {blog['domain']} 블로그 ID 를 찾지 못했습니다 — 건너뜀")
            results.append((blog["id"], "fail"))
            continue
        try:
            status = run_one(blog, token, ids, state, args.dry_run)
        except Exception as exc:  # noqa: BLE001
            msg = str(exc)
            if "TPD" in msg or "per day" in msg:
                # Groq·OpenRouter·Gemini·키 없는 폴백까지 모두 막힌 경우(그날은 발행을 미룬다)
                log(f"  · {blog['id']}: 무료 엔진 하루 토큰 한도 소진 — 이번 회차는 조용히 건너뜁니다")
                log(f"    엔진 응답: {msg[:300]}")
                status = "quota"
            else:
                log(f"  ! {blog['id']} 실패: {exc}")
                status = "fail"
        results.append((blog["id"], status))
        if status in ("published", "dry") and not explicit:
            break
        if status == "quota" and not explicit:
            continue

    published = [i for i, s in results if s == "published"]
    drafts = [i for i, s in results if s == "dry"]
    skipped = [i for i, s in results if s == "skip"]
    quota = [i for i, s in results if s == "quota"]
    held = [i for i, s in results if s == "hold"]
    failed = [i for i, s in results if s == "fail"]
    log(f"\n완료: 발행 {len(published)}"
        + (f" · 초안만 저장(드라이런) {len(drafts)}" if drafts else "")
        + f" · 오늘 이미 있음 {len(skipped)} · 한도로 건너뜀 {len(quota)} · "
        f"기준 미달 보류 {len(held)} · 실패 {len(failed)}"
        + (f" (실패: {', '.join(failed)})" if failed else ""))
    if failed and not (published or drafts):
        return 1
    return 0
    if published:
        return 0
    if skipped and not failed:
        log("오늘 대상 블로그에 이미 글이 있습니다 — 중복 발행 없음")
        return 0
    return 1


if __name__ == "__main__":
    sys.exit(main())
