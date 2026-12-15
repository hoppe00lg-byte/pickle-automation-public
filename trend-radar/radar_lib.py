"""블로그·유튜브 트렌드 레이더 공통 모듈.

외부 라이브러리는 `requests`만 쓴다(환경에 이미 설치됨). 나머지는 표준 라이브러리.
- HTTP 세션/재시도
- 한국어 수치·상대시간 파싱 ('48.5만명', '5일 전')
- 발행 이력(notes.md) 읽어 중복 판정
"""
from __future__ import annotations

import html
import json
import os
import random
import re
import time
import unicodedata
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from pathlib import Path

import requests

KST = timezone(timedelta(hours=9))
ROOT = Path(__file__).resolve().parents[1]
RADAR_DIR = Path(__file__).resolve().parent
OUTPUT_DIR = RADAR_DIR / "output"
CACHE_DIR = RADAR_DIR / "cache"

UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36")
HEADERS = {
    "User-Agent": UA,
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "ko-KR,ko;q=0.9,en-US;q=0.8,en;q=0.7",
}


def now_kst() -> datetime:
    return datetime.now(KST)


def session() -> requests.Session:
    s = requests.Session()
    s.headers.update(HEADERS)
    s.cookies.set("CONSENT", "YES+cb", domain=".youtube.com")
    s.cookies.set("SOCS", "CAI", domain=".google.com")
    return s


class SourceLog:
    """소스별 성공/실패를 모아 출력 파일 헤더에 남긴다."""

    def __init__(self) -> None:
        self.rows: list[dict] = []

    def add(self, name: str, ok: bool, detail: str = "", items: int = 0,
            seconds: float = 0.0) -> None:
        self.rows.append({
            "source": name, "ok": ok, "items": items,
            "seconds": round(seconds, 2), "detail": detail,
        })

    def markdown(self) -> str:
        lines = ["| 소스 | 상태 | 수집 | 소요 | 비고 |", "|---|---|---|---|---|"]
        for r in self.rows:
            state = "✅" if r["ok"] else "⚠️"
            detail = (r["detail"] or "").replace("|", "/")[:80]
            lines.append(f"| {r['source']} | {state} | {r['items']}건 | "
                         f"{r['seconds']}s | {detail} |")
        return "\n".join(lines)

    def failed(self) -> list[dict]:
        return [r for r in self.rows if not r["ok"]]


def polite_sleep(lo: float = 0.6, hi: float = 1.3) -> None:
    time.sleep(random.uniform(lo, hi))


def http_get(sess: requests.Session, url: str, params: dict | None = None,
             timeout: int = 25, retries: int = 2, allow_redirects: bool = True
             ) -> requests.Response | None:
    last = None
    for attempt in range(retries + 1):
        try:
            r = sess.get(url, params=params, timeout=timeout,
                         allow_redirects=allow_redirects)
            if r.status_code == 200:
                return r
            last = f"HTTP {r.status_code}"
        except Exception as exc:                      # noqa: BLE001
            last = f"{type(exc).__name__}: {exc}"
        time.sleep(1.2 * (attempt + 1))
    print(f"  [warn] GET 실패 {url[:90]} -> {last}")
    return None


def http_post_json(sess: requests.Session, url: str, body: dict,
                   timeout: int = 30, retries: int = 2) -> dict | None:
    last = None
    for attempt in range(retries + 1):
        try:
            r = sess.post(url, json=body, timeout=timeout)
            if r.status_code == 200:
                return r.json()
            last = f"HTTP {r.status_code}"
        except Exception as exc:                      # noqa: BLE001
            last = f"{type(exc).__name__}: {exc}"
        time.sleep(1.5 * (attempt + 1))
    print(f"  [warn] POST 실패 {url[:90]} -> {last}")
    return None


# ---------------------------------------------------------------- 텍스트 파싱
_TAG_RE = re.compile(r"<[^>]+>")


def strip_html(text: str) -> str:
    if not text:
        return ""
    text = _TAG_RE.sub(" ", text)
    return re.sub(r"\s+", " ", html.unescape(text)).strip()


_NUM_RE = re.compile(r"([0-9][0-9,]*(?:\.[0-9]+)?)\s*(조|억|만|천)?")


def parse_count(text: str | None) -> int | None:
    """'조회수 40,848회' '구독자 48.5만명' '1.2천명' '200+' '조회수 없음' → int."""
    if not text:
        return None
    if "없음" in text or "no views" in text.lower():
        return 0
    m = _NUM_RE.search(text.replace(" ", ""))
    if not m:
        return None
    value = float(m.group(1).replace(",", ""))
    unit = m.group(2)
    mult = {"조": 10 ** 12, "억": 10 ** 8, "만": 10 ** 4, "천": 10 ** 3}.get(unit, 1)
    return int(round(value * mult))


def parse_relative_time(text: str | None, now: datetime | None = None) -> float | None:
    """'3시간 전' '5일 전' '2주 전' '1개월 전' → 경과 시간(시간 단위)."""
    if not text:
        return None
    t = text.strip()
    m = re.search(r"(\d+)\s*(초|분|시간|일|주|개월|달|년)\s*전", t)
    if m:
        n = int(m.group(1))
        unit = m.group(2)
        hours = {"초": 1 / 3600, "분": 1 / 60, "시간": 1, "일": 24,
                 "주": 168, "개월": 730, "달": 730, "년": 8760}[unit]
        return n * hours
    if "방금" in t or "초 전" in t:
        return 0.05
    if "어제" in t:
        return 24.0
    if "오늘" in t:
        return 3.0
    m = re.search(r"(\d+)\s*(hours?|days?|weeks?|months?|years?)\s+ago", t, re.I)
    if m:
        n = int(m.group(1))
        unit = m.group(2).lower().rstrip("s")
        return n * {"hour": 1, "day": 24, "week": 168, "month": 730,
                    "year": 8760}[unit]
    return None


def parse_duration_seconds(text: str | None) -> int | None:
    """'8:13' '1:02:33' → 초."""
    if not text:
        return None
    parts = text.strip().split(":")
    if not all(p.isdigit() for p in parts):
        return None
    total = 0
    for p in parts:
        total = total * 60 + int(p)
    return total


def parse_rss_date(text: str | None) -> datetime | None:
    if not text:
        return None
    try:
        dt = parsedate_to_datetime(text)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(KST)
    except Exception:                                 # noqa: BLE001
        return None


def norm_text(text: str) -> str:
    text = unicodedata.normalize("NFKC", text or "").lower()
    return re.sub(r"[^0-9a-z가-힣&+ ]", " ", text)


_STOP = {"방법", "정리", "총정리", "완벽", "가이드", "하는", "하는법", "무엇", "어떻게",
         "그리고", "하지만", "때문", "위해", "대한", "오늘", "내일", "지금", "이번"}


def tokens(text: str) -> list[str]:
    return [t for t in norm_text(text).split() if t not in _STOP]


def bigrams(text: str) -> set[str]:
    s = norm_text(text).replace(" ", "")
    if len(s) < 2:
        return {s} if s else set()
    return {s[i:i + 2] for i in range(len(s) - 1)}


def similarity(a: str, b: str) -> float:
    """한국어 형태소 분석 없이 2-gram 자카드 + 포함률 + 부분문자열 포함으로 유사도 판정.

    발행 이력처럼 긴 제목과 짧은 주제어를 비교할 때는 자카드가 과소평가되므로
    '작은 쪽 기준 포함률'을 함께 본다.
    """
    na, nb = norm_text(a).replace(" ", ""), norm_text(b).replace(" ", "")
    if not na or not nb:
        return 0.0
    if len(na) >= 3 and (na in nb or nb in na):
        return 0.9
    ga, gb = bigrams(a), bigrams(b)
    if not ga or not gb:
        return 0.0
    inter = len(ga & gb)
    jaccard = inter / len(ga | gb)
    containment = inter / min(len(ga), len(gb))
    return max(jaccard, 0.95 * containment)


# ---------------------------------------------------------------- 발행 이력
BLOCKBRIEF_NOTES = (ROOT / "scheduled-actions" / "✍️-블록브리핑-블로그-자동-발행"
                    / "notes.md")
GOOGLE_BLOG_NOTES = (ROOT / "scheduled-actions" / "📝-구글-블로그-6개-애드센스-글-발행"
                     / "notes.md")


def load_published_titles(limit_days: int = 120) -> list[dict]:
    """두 notes.md에서 최근 발행 제목을 뽑는다(중복 제거 필터용)."""
    out: list[dict] = []
    cutoff = now_kst() - timedelta(days=limit_days)

    if BLOCKBRIEF_NOTES.exists():
        for line in BLOCKBRIEF_NOTES.read_text(encoding="utf-8").splitlines():
            # 형식: `- 2026-11-21 20:05 | 코인뉴스 | 제목 | URL`
            m = re.match(r"^-\s*(\d{4}-\d{2}-\d{2})[^|]*\|\s*([^|]+)\|\s*([^|]+)", line)
            if not m:
                continue
            try:
                dt = datetime.strptime(m.group(1), "%Y-%m-%d").replace(tzinfo=KST)
            except ValueError:
                continue
            title = m.group(3).strip().strip("*")
            if len(title) < 8:
                continue
            out.append({"date": m.group(1), "title": title,
                        "blog": "블록브리핑(네이버)", "recent": dt >= cutoff})

    if GOOGLE_BLOG_NOTES.exists():
        cur_date, cur_blog = None, "구글 블로그"
        for line in GOOGLE_BLOG_NOTES.read_text(encoding="utf-8").splitlines():
            dm = re.search(r"(\d{4}-\d{2}-\d{2})", line)
            if dm:
                cur_date = dm.group(1)
            bm = re.search(r"발행 완료\s*—\s*#\d+\s*(.+)", line)
            if bm:
                cur_blog = bm.group(1).strip()
            tm = re.search(r"제목:\s*(.+)", line)
            if tm:
                title = tm.group(1).strip().strip("*").strip()
                try:
                    dt = datetime.strptime(cur_date or "", "%Y-%m-%d").replace(tzinfo=KST)
                except ValueError:
                    dt = None
                out.append({"date": cur_date or "", "title": title,
                            "blog": cur_blog, "recent": bool(dt and dt >= cutoff)})
    return out


def is_duplicate(candidate: str, published: list[dict], threshold: float = 0.34
                 ) -> dict | None:
    """이미 다룬 주제면 그 발행 이력을 돌려준다."""
    best, best_sim = None, 0.0
    cand_tokens = set(tokens(candidate))
    for pub in published:
        sim = similarity(candidate, pub["title"])
        shared = cand_tokens & set(tokens(pub["title"]))
        if len(shared) >= 2:
            sim = max(sim, 0.45)
        if sim > best_sim:
            best, best_sim = pub, sim
    if best and best_sim >= threshold:
        result = dict(best)
        result["similarity"] = round(best_sim, 2)
        return result
    return None


# ---------------------------------------------------------------- 캐시
def load_cache(name: str) -> dict:
    path = CACHE_DIR / name
    if path.exists():
        try:
            return json.loads(path.read_text(encoding="utf-8"))
        except Exception:                             # noqa: BLE001
            return {}
    return {}


def save_cache(name: str, data: dict) -> None:
    CACHE_DIR.mkdir(parents=True, exist_ok=True)
    (CACHE_DIR / name).write_text(json.dumps(data, ensure_ascii=False, indent=1),
                                  encoding="utf-8")


def ensure_dirs() -> None:
    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    CACHE_DIR.mkdir(parents=True, exist_ok=True)


def fmt_num(n: int | None) -> str:
    if n is None:
        return "-"
    if n >= 10 ** 8:
        return f"{n / 10 ** 8:.1f}억"
    if n >= 10 ** 4:
        return f"{n / 10 ** 4:.1f}만"
    if n >= 1000:
        return f"{n:,}"
    return str(n)
