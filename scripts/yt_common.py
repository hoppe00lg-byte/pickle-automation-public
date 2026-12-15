#!/usr/bin/env python3
"""유튜브 초안 파이프라인 공통 모듈.

`generate_youtube_drafts.py`(대본 생성)와 `render_shorts.py`(ffmpeg 렌더)가 함께 쓴다.
표준 라이브러리만 사용한다(Gemini REST·구글 뉴스 RSS 직접 호출, pip 설치 없음).
"""
from __future__ import annotations

import base64
import json
import os
import re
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
YT_DIR = ROOT / "youtube-drafts"
RADAR_JSON = ROOT / "trend-radar" / "output" / "radar-youtube.json"
RADAR_MD = ROOT / "trend-radar" / "output" / "radar-youtube.md"
API_ROOT = "https://generativelanguage.googleapis.com/v1beta"
UA = "Mozilla/5.0 (compatible; pickle-automation-youtube/1.0; +https://insightbriefnews.com)"

# 무료/저비용 모델 폴백 체인(앞에서부터 시도, 모델 없음·권한 오류면 다음으로).
MODEL_CHAIN = [
    "gemini-3.5-flash",
    "gemini-flash-lite-latest",
    "gemini-3.1-flash-lite",
    "gemini-2.5-flash",
]

# 분야 → 채널
SHORTS_CATEGORY_PRIORITY = ["생활정보·지원금·절약", "은퇴·연금·재테크", "건강·시니어"]
LONGFORM_CATEGORY_PRIORITY = ["역사·미스터리", "은퇴·연금·재테크", "건강·시니어"]

# 공개 콘텐츠에 절대 나오면 안 되는 문자열 (신상·실제 회사·거주지 비노출)
DENYLIST = [
    # 공개 저장소 노출 방지: 신상·연락처 금지 문자열은 평문 대신 base64로만 두고 여기서 디코드합니다.
    base64.b64decode(_s).decode("utf-8") for _s in (
        "7JyI7Iqk66mU7J2065Oc", "67mE7Jeg7J247YSw64K07IWU64Kg", "67mE7Jeg7J247YSw64K07IWU64SQ", "67mE7Jeg7JWE7J20",
        "Qk3snbjthLDrgrTshZTrgqA=", "Qk0gSW50ZXJuYXRpb25hbA==", "7J207KKF6re8", "7J207IiY7ZiE",
        "7J207KeA7Jyk", "67Cx7ISd64+Z", "7J287IKw64+Z6rWs", "6rOg7JaR7Iuc",
        "aG9wcGUwMA==", "ODI4OC04NjU4", "ODI4ODg2NTg=", "7KuR7J207JuU65Oc",
        "6rCc7J247ZqM7IOd", "7Iuk7JeF6riJ7Jes", "64K07J2867Cw7JuA7Lm065Oc",
    )
]
PLACEHOLDER_PATTERNS = [r"\{\{.*?\}\}", r"\bTODO\b", r"\bTBD\b", r"lorem ipsum", r"\bXXX\b", r"\[INSERT"]


# ---------------------------------------------------------------- 시간·파일
def kst_now() -> datetime:
    return datetime.now(KST)


def today_kst() -> str:
    return kst_now().strftime("%Y-%m-%d")


def ensure_dir(path: Path) -> Path:
    path.mkdir(parents=True, exist_ok=True)
    return path


def write_json(path: Path, data) -> None:
    ensure_dir(path.parent)
    path.write_text(json.dumps(data, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")


def read_json(path: Path, default=None):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001
        return default


# ---------------------------------------------------------------- HTTP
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
                      limit: int = 6, period: str = "14d") -> list[dict]:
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
        if source and title.endswith(" - " + source):
            title = title[: -(len(source) + 3)]
        published = ""
        if pub:
            try:
                published = datetime.strptime(pub, "%a, %d %b %Y %H:%M:%S %Z").replace(
                    tzinfo=timezone.utc).astimezone(KST).strftime("%Y-%m-%d %H:%M")
            except ValueError:
                published = pub[:22]
        out.append({"title": title, "url": link, "source": source, "published": published})
        if len(out) >= limit:
            break
    return out


# ---------------------------------------------------------------- 레이더 입력
def _md_categories(path: Path) -> dict[str, list[dict]]:
    """radar-youtube.md 표를 JSON 없이 읽는 폴백 파서."""
    cats: dict[str, list[dict]] = {}
    current = None
    for line in path.read_text(encoding="utf-8").splitlines():
        m = re.match(r"^###\s+(.+)$", line)
        if m:
            head = m.group(1).split("→")[0]
            head = re.sub(r"^[^\w가-힣]+", "", head).strip()
            current = head
            cats.setdefault(current, [])
            continue
        if not current or not line.startswith("|"):
            continue
        cells = [c.strip() for c in line.strip().strip("|").split("|")]
        if len(cells) < 4 or not cells[0].isdigit():
            continue
        link = re.search(r"\[(.+?)\]\((\S+?)\)", cells[1])
        if not link:
            continue
        try:
            score = float(cells[-1])
        except ValueError:
            score = 0.0
        cats[current].append({
            "title": link.group(1).replace("\\|", "|"),
            "url": link.group(2),
            "channel": re.sub(r"\(.*?\)", "", cells[2]).strip(),
            "score": score,
            "category": current,
            "source": "radar-youtube.md",
        })
    return cats


def load_radar_youtube() -> tuple[dict[str, list[dict]], dict, str]:
    """(categories, shorts_reference, generated_at) — JSON 우선, 없으면 MD."""
    data = read_json(RADAR_JSON)
    if data and isinstance(data.get("categories"), dict):
        return data["categories"], data.get("shorts") or {}, data.get("generated_at", "")
    if RADAR_MD.exists():
        return _md_categories(RADAR_MD), {}, "(md 폴백)"
    return {}, {}, ""


def pick_candidates(categories: dict[str, list[dict]], priority: list[str]) -> list[dict]:
    """우선순위 분야부터 차례로 후보를 늘어놓는다(1순위가 비면 다음 분야)."""
    items: list[dict] = []
    for cat in priority:
        for it in categories.get(cat, []):
            items.append({**it, "category": it.get("category") or cat})
    seen, out = set(), []
    for it in items:
        key = it.get("url") or it.get("title")
        if key in seen:
            continue
        seen.add(key)
        out.append(it)
    return out


def radar_items_for(categories: dict[str, list[dict]], category: str, limit: int = 5) -> list[dict]:
    return [it for it in categories.get(category, [])][:limit]


# ---------------------------------------------------------------- 중복 주제 차단
STOPWORDS = {
    "정부", "발표", "총정리", "정리", "방법", "가지", "최대", "진짜", "충격", "결국", "여러분",
    "최초", "공개", "놀라운", "사실", "이유", "이것", "그것", "대한", "위한", "있는", "없는",
    "합니다", "입니다", "영상", "오늘", "지금", "다시", "모두", "모든", "아직", "바로",
}


def topic_signature(text: str) -> set[str]:
    tokens = re.findall(r"[가-힣]{2,}|[A-Za-z]{3,}|\d{2,}", text or "")
    return {t for t in tokens if t not in STOPWORDS}


def similarity(a: set[str], b: set[str]) -> float:
    if not a or not b:
        return 0.0
    return len(a & b) / len(a | b)


def recent_topics(prefix: str, days: int = 14) -> list[dict]:
    """최근 초안의 주제 목록 [{date, title, signature}]."""
    out: list[dict] = []
    if not YT_DIR.exists():
        return out
    cutoff = kst_now() - timedelta(days=days)
    for folder in sorted(YT_DIR.iterdir(), reverse=True):
        if not folder.is_dir() or folder.name.startswith("_"):
            continue
        try:
            folder_date = datetime.strptime(folder.name, "%Y-%m-%d").replace(tzinfo=KST)
        except ValueError:
            continue
        if folder_date < cutoff:
            continue
        draft = read_json(folder / prefix / "draft.json", {}) or {}
        title = draft.get("title") or ((draft.get("topic") or {}).get("source_title") or "")
        if not title:
            continue
        out.append({"date": folder.name, "title": title, "signature": topic_signature(title)})
    return out


# ---------------------------------------------------------------- Gemini
class GeminiError(RuntimeError):
    pass


def call_gemini(prompt: str, max_output_tokens: int, model_chain: list[str] | None = None,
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

    errors: list[str] = []
    for model in (model_chain or MODEL_CHAIN):
        url = f"{API_ROOT}/models/{model}:generateContent?key={urllib.parse.quote(api_key)}"
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        for attempt in range(3):
            try:
                req = urllib.request.Request(url, data=body, headers={"Content-Type": "application/json"})
                with urllib.request.urlopen(req, timeout=300) as r:
                    data = json.loads(r.read().decode("utf-8"))
                cand = (data.get("candidates") or [{}])[0]
                text = "".join(p.get("text", "") for p in (cand.get("content") or {}).get("parts", []))
                if not text.strip():
                    raise GeminiError(f"빈 응답(finishReason={cand.get('finishReason')})")
                if cand.get("finishReason") == "MAX_TOKENS":
                    errors.append(f"{model} MAX_TOKENS(응답 잘림)")
                    break  # 다음 모델로 (더 긴 응답을 못 받았으므로 재시도 의미 없음)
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
                    break
                if code in (429, 500, 503, 504):
                    if attempt >= 1:
                        print(f"  · {model} HTTP {code} — 다음 모델로 전환", file=sys.stderr)
                        break
                    wait = [8, 20][attempt]
                    print(f"  · {model} HTTP {code} — {wait}s 후 재시도", file=sys.stderr)
                    time.sleep(wait)
                    continue
                break
            except Exception as exc:  # noqa: BLE001
                errors.append(f"{model} {type(exc).__name__}: {exc}")
                time.sleep(6 * (attempt + 1))
                continue
    raise GeminiError("모든 모델 시도 실패: " + " | ".join(errors[-4:]))


def extract_json(text: str) -> dict:
    """모델이 JSON 앞뒤에 텍스트를 붙여도 가장 큰 객체를 건져낸다."""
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


# ---------------------------------------------------------------- 검수
def count_chars_no_space(text: str) -> int:
    return len(re.sub(r"\s+", "", text or ""))


def spoken_seconds(text: str, chars_per_sec: float = 5.2) -> float:
    """한국어 나레이션 길이 추정(공백 제외 글자 / 초당 5.2자)."""
    return max(0.8, count_chars_no_space(text) / chars_per_sec)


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


# ---------------------------------------------------------------- ASS 자막
ASS_HEADER = """[Script Info]
; {note}
ScriptType: v4.00+
PlayResX: 1080
PlayResY: 1920
WrapStyle: 0
ScaledBorderAndShadow: yes
YCbCr Matrix: TV.709

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: Sub,{font},74,&H00FFFFFF,&H00F0F0F0,&H00000000,&H78000000,-1,0,0,0,100,100,0.2,0,1,6,1.4,2,70,70,300,1
Style: Chip,{font},38,&H0033E1FF,&H0033E1FF,&H00101010,&HB4000000,0,0,0,0,100,100,0.8,0,3,10,0,7,60,60,120,1
Style: Label,{font},34,&H00FFFFFF,&H00FFFFFF,&H00101010,&HB4000000,0,0,0,0,100,100,0.6,0,1,4,0,8,60,60,150,1

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
"""


def ass_time(t: float) -> str:
    t = max(0.0, t)
    h = int(t // 3600)
    m = int((t % 3600) // 60)
    s = t % 60
    return f"{h:d}:{m:02d}:{s:05.2f}"


def ass_escape(text: str) -> str:
    return (text or "").replace("{", "(").replace("}", ")").replace("\n", " ").strip()


def wrap_subtitle(text: str, chars_per_line: int = 14) -> str:
    """숏폼 자막: 한 줄 14자 안팎, 최대 2줄로 끊는다."""
    t = ass_escape(text)
    if len(t) <= chars_per_line:
        return t
    words = t.split(" ")
    lines, cur = [], ""
    for w in words:
        if not cur:
            cur = w
        elif len(cur) + 1 + len(w) <= chars_per_line:
            cur += " " + w
        else:
            lines.append(cur)
            cur = w
    if cur:
        lines.append(cur)
    if len(lines) == 1 and len(lines[0]) > chars_per_line:
        # 띄어쓰기 없이 긴 경우(숫자·단위 등)는 글자 수로 자른다
        s = lines[0]
        lines = [s[:chars_per_line], s[chars_per_line:chars_per_line * 2]]
    return "\\N".join(lines[:2])


def write_shorts_ass(path: Path, scenes: list[dict], durations: list[float], offset: float,
                     chip: str = "", timing_note: str = "") -> None:
    """장면별 자막. durations[i]는 i번 장면의 화면 길이(초)."""
    lines: list[str] = []
    t = offset
    for i, sc in enumerate(scenes):
        d = max(0.6, durations[i])
        start, end = t, t + d
        txt = wrap_subtitle(sc.get("narration", ""))
        if txt:
            lines.append(f"Dialogue: 0,{ass_time(start + 0.04)},{ass_time(end - 0.02)},Sub,,0,0,0,,{txt}")
        t = end
    if chip:
        lines.append(f"Dialogue: 1,{ass_time(offset)},{ass_time(t - 0.05)},Chip,,0,0,0,,{ass_escape(chip)}")
    note = timing_note or "shorts 자막 (고대비 흰 글자 + 검은 외곽선)"
    path.write_text(ASS_HEADER.format(note=note, font="Noto Sans KR Medium") + "\n".join(lines) + "\n",
                    encoding="utf-8")


# ---------------------------------------------------------------- 텍스트 파일
def script_table_markdown(scenes: list[dict], durations: list[float], offset: float = 0.0) -> str:
    rows = ["| # | 시작 | 길이 | 자막(내레이션) | 화면 문구 | 이미지 프롬프트 |",
            "|---|---|---|---|---|---|"]
    t = offset
    for i, sc in enumerate(scenes):
        rows.append(f"| {sc.get('i', i + 1)} | {ass_time(t)} | {durations[i]:.1f}s | "
                    f"{ass_escape(sc.get('narration', ''))} | {ass_escape(sc.get('card', ''))} | "
                    f"{ass_escape(sc.get('image_prompt', ''))[:160]} |")
        t += durations[i]
    return "\n".join(rows)
