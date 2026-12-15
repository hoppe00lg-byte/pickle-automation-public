#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""industry_daily_12.py — 「전체 산업 데일리 12선」 후보 초안을 0원으로 만든다.

피클 예약 작업(🗞️ 인사이트 브리프 국가별 산업 데일리 12선)이 매일 07:15 KST에
직접 조사·작성하던 것을, 여기서는 **국가별 대표 언론의 그날 기사 후보 12건**과
**카드에 쓸 2~3문장 요약**까지 미리 만들어 둔다. 발행(카드뉴스 JSON·4개국어 원고)은
여전히 피클이 판단해 한다.

원칙
  · 원문에 없는 숫자를 만들지 않는다. 요약에 허용되는 숫자는 제목·설명에 있던 것만.
  · 요약 생성에 실패하면(키 없음·한도 초과) 제목·언론사·시각·링크만 남긴다(추정 금지).
  · 같은 링크는 7일 안에 다시 넣지 않는다(state/industry-daily.json).
  · 출력은 reports/industry-daily/{YYYY-MM-DD}.md 와 .json 두 개뿐 — 사이트는 건드리지 않는다.

사용
  python3 scripts/industry_daily_12.py                # 내일(KST) 아침용 초안
  python3 scripts/industry_daily_12.py --date 2026-12-09
  python3 scripts/industry_daily_12.py --no-llm        # 요약 없이 후보만
  python3 scripts/industry_daily_12.py --dry-run       # 저장하지 않고 화면에만
"""
from __future__ import annotations

import argparse
import html
import json
import os
import re
import sys
import time
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone
from xml.etree import ElementTree as ET

KST = timezone(timedelta(hours=9))
ROOT = os.path.abspath(os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
OUT_DIR = os.path.join(ROOT, "reports", "industry-daily")
STATE = os.path.join(ROOT, "state", "industry-daily.json")
UA = "Mozilla/5.0 (compatible; insight-brief-desk/1.0)"

# 12선 슬롯 — 국가 × 산업. (국가코드, 국가명, 산업, 검색어, hl, gl, ceid)
SLOTS = [
    ("ko", "한국", "수출·반도체", "반도체 수출 수출입 동향", "ko", "KR", "KR:ko"),
    ("ko", "한국", "증시·금리", "코스피 외국인 순매수 금리", "ko", "KR", "KR:ko"),
    ("ko", "한국", "자동차·배터리", "현대차 배터리 전기차", "ko", "KR", "KR:ko"),
    ("en", "미국", "시장·연준", "Federal Reserve rate decision markets", "en", "US", "US:en"),
    ("en", "미국", "AI 인프라", "AI data center capex chip demand", "en", "US", "US:en"),
    ("en", "미국", "무역·관세", "tariff trade policy imports", "en", "US", "US:en"),
    ("en", "미국", "에너지·원자재", "oil price OPEC inventories", "en", "US", "US:en"),
    ("ja", "일본", "증시·엔화", "日経平均 円相場 日銀", "ja", "JP", "JP:ja"),
    ("ja", "일본", "반도체·설비투자", "半導体 設備投資 増産", "ja", "JP", "JP:ja"),
    ("ja", "일본", "자동차·무역", "自動車 輸出 通商", "ja", "JP", "JP:ja"),
    ("zh", "중국", "증시·경기지표", "中国 股市 PMI 经济", "zh-CN", "CN", "CN:zh-Hans"),
    ("zh", "중국", "전기차·부동산", "新能源汽车 房地产 政策", "zh-CN", "CN", "CN:zh-Hans"),
]

# 주요 언론사 가중치 — 같은 시각이면 이 목록을 먼저 쓴다(사용자 지시: 국가별 최고 인지도 언론 우선).
PREFERRED = {
    "ko": ["조선일보", "중앙일보", "동아일보", "한국경제", "매일경제", "연합뉴스", "서울경제"],
    "en": ["WSJ", "The Wall Street Journal", "New York Times", "Bloomberg", "CNBC", "Reuters", "Financial Times"],
    "ja": ["日経", "Nikkei", "読売", "朝日", "NHK", "ロイター", "Bloomberg"],
    "zh": ["澎湃", "财新", "財新", "新华", "新華", "SCMP", "路透", "第一财经"],
}


# 대표 언론도 아니고 기사 원문을 확인하기 어려운 종합·SEO·블로그성 출처 — 후보에서 뺀다.
JUNK = re.compile(
    r"(다나와|Infoseek|JournalArta|Startup Fortune|tmgm|Howl|BigGo|さっつー|개미뉴스|"
    r"블로그|티스토리|blogspot|wordpress|medium\.com|reddit|youtube|instagram|"
    r"쿠팡|naver\.com\/shopping|price|coupon|forex\.com|broker)", re.I)


def is_junk(item: dict) -> bool:
    return bool(JUNK.search(f"{item.get('source', '')} {item.get('title', '')}"))


def kst_now() -> datetime:
    return datetime.now(KST)


def fetch(url: str, timeout: int = 20) -> bytes:
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept-Language": "ko,en;q=0.8"})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.read()


def gnews_url(query: str, hl: str, gl: str, ceid: str) -> str:
    # when:2d — 구글 뉴스 RSS 기본 정렬이 '관련도'라 3~4일 전 기사가 섞인다. 최근 2일로 좁힌다.
    q = urllib.parse.quote(f"{query} when:2d")
    return f"https://news.google.com/rss/search?q={q}&hl={hl}&gl={gl}&ceid={ceid}"


def parse_rss(raw: bytes) -> list[dict]:
    items: list[dict] = []
    try:
        root = ET.fromstring(raw)
    except ET.ParseError:
        return items
    for it in root.iter("item"):
        title = html.unescape((it.findtext("title") or "").strip())
        link = (it.findtext("link") or "").strip()
        pub = (it.findtext("pubDate") or "").strip()
        src_el = it.find("source")
        source = html.unescape(src_el.text.strip()) if src_el is not None and src_el.text else ""
        if not title or not link:
            continue
        items.append({"title": title, "link": link, "pub": pub, "source": source})
    return items


def pub_dt(pub: str) -> datetime | None:
    for fmt in ("%a, %d %b %Y %H:%M:%S %Z", "%a, %d %b %Y %H:%M:%S %z", "%Y-%m-%dT%H:%M:%SZ"):
        try:
            dt = datetime.strptime(pub, fmt)
            return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
        except ValueError:
            continue
    return None


def pick(items: list[dict], lang: str, used_links: set[str], used_titles: set[str]) -> dict | None:
    """최신순 + 주요 언론 가중치. 이미 쓴 링크·비슷한 제목은 건너뛴다."""
    pref = PREFERRED.get(lang, [])
    scored = []
    for it in items:
        if it["link"] in used_links or is_junk(it):
            continue
        key = re.sub(r"[^0-9A-Za-z가-힣一-龥ぁ-んァ-ケ]", "", it["title"])[:28]
        if key and key in used_titles:
            continue
        dt = pub_dt(it["pub"])
        age_h = 99.0 if dt is None else max(0.0, (kst_now() - dt).total_seconds() / 3600.0)
        if age_h > 36.0:
            continue  # 이틀 넘은 기사는 그날 12선으로 쓰지 않는다
        # 주요 언론 가중치 — 최대 14시간까지 '조금 오래돼도 대표 언론'이 이기게 한다.
        # (SEO 종합·블로그성 사이트가 1~2시간 빠르다는 이유로 뽑히던 문제, 2026-12-08 실측)
        bonus = 0.0
        hay = f"{it['source']} {it['title']}".lower()
        for i, name in enumerate(pref):
            if name.lower() in hay:
                bonus = max(0.0, 14.0 - i * 1.0)
                break
        scored.append((age_h - bonus, it, key))
    if not scored:
        return None
    scored.sort(key=lambda x: x[0])
    _, best, key = scored[0]
    best["key"] = key
    best["ageH"] = round(99.0 if pub_dt(best["pub"]) is None else (kst_now() - pub_dt(best["pub"])).total_seconds() / 3600.0, 1)
    return best


def groq_summary(slot: tuple, item: dict) -> str:
    """카드에 쓸 2문장 요약. 숫자는 제목에 있는 것만 쓰게 프롬프트에서 못 박는다.

    0원 엔진: Groq 무료 모델을 먼저 쓰고, 한도·장애로 막히면 llm_client 가
    OpenRouter `meta/muse-ember-1.1:free` 로 자동 폴백한다(2026-12-09 추가).
    둘 다 없으면 요약 없이 제목만 남긴다.
    """
    if not (os.environ.get("GROQ_API_KEY", "").strip() or os.environ.get("OPENROUTER_API_KEY", "").strip()):
        return ""
    _, country, sector, _, _, _, _ = slot
    prompt = (
        "다음 외신 제목 하나로 한국어 카드 요약을 씁니다.\n"
        f"국가: {country} / 산업: {sector}\n"
        f"제목: {item['title']}\n"
        f"언론사: {item['source']}\n\n"
        "규칙:\n"
        "1) 정확히 2문장, 90~150자.\n"
        "2) 제목에 없는 숫자·기관명·전망을 새로 만들지 않는다. 제목에 있는 숫자만 그대로 쓴다.\n"
        "3) '가능성이 높다', '주목된다', '시사점이 크다' 같은 상투어를 쓰지 않는다.\n"
        "4) 첫 문장은 무슨 일이 있었는지, 둘째 문장은 그 숫자가 어디에 걸리는지.\n"
        "5) 설명 없이 요약문 두 문장만 출력한다."
    )
    try:
        from llm_client import call_llm  # 같은 scripts/ 폴더
        text, _model = call_llm(prompt, max_output_tokens=400, temperature=0.2,
                                purpose="script", timeout=45)
        text = text.strip()
    except Exception as exc:  # noqa: BLE001 — 한도·키 문제로 초안 전체를 실패시키지 않는다
        print(f"[12선] 요약 생성 실패({item['source']}): {str(exc)[:120]}")
        return ""
    text = re.sub(r"^[\-\*\d\.\s]+", "", text).replace("\n", " ").strip()
    return text[:400]


def load_state() -> dict:
    try:
        with open(STATE, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, json.JSONDecodeError):
        return {"seen": {}}


def save_state(state: dict) -> None:
    os.makedirs(os.path.dirname(STATE), exist_ok=True)
    cutoff = (kst_now() - timedelta(days=7)).strftime("%Y-%m-%d")
    state["seen"] = {k: v for k, v in state.get("seen", {}).items() if v >= cutoff}
    with open(STATE, "w", encoding="utf-8") as f:
        json.dump(state, f, ensure_ascii=False, indent=1, sort_keys=True)
        f.write("\n")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--date", default="", help="초안 날짜 YYYY-MM-DD (기본: 내일 KST)")
    ap.add_argument("--no-llm", action="store_true", help="요약 없이 후보만")
    ap.add_argument("--dry-run", action="store_true", help="파일을 쓰지 않고 화면에만 출력")
    args = ap.parse_args()

    target = (datetime.strptime(args.date, "%Y-%m-%d").date() if args.date
              else (kst_now() + timedelta(days=1)).date())
    state = load_state()
    seen = state.get("seen", {})
    used_links = set(seen.keys())
    used_titles: set[str] = set()

    picks: list[dict] = []
    for slot in SLOTS:
        code, country, sector, query, hl, gl, ceid = slot
        items: list[dict] = []
        for attempt in range(3):
            try:
                items = parse_rss(fetch(gnews_url(query, hl, gl, ceid)))
                break
            except Exception as exc:  # noqa: BLE001
                code_429 = "429" in str(exc)
                print(f"[12선] {country}/{sector} 수집 실패({attempt + 1}/3): {str(exc)[:100]}")
                time.sleep(6 if code_429 else 2)
        time.sleep(1.5)  # 슬롯 연속 요청으로 429가 나지 않게
        best = pick(items, code, used_links, used_titles)
        if not best:
            print(f"[12선] {country}/{sector} 후보 없음")
            continue
        used_links.add(best["link"])
        if best.get("key"):
            used_titles.add(best["key"])
        summary = "" if args.no_llm else groq_summary(slot, best)
        if not args.no_llm:
            time.sleep(1.5)  # 무료 한도(RPM) 보호
        pref_hit = any(n.lower() in f"{best['source']} {best['title']}".lower()
                       for n in PREFERRED.get(code, []))
        picks.append({
            "no": len(picks) + 1,
            "verifiedSource": pref_hit,
            "country": country,
            "countryCode": code,
            "sector": sector,
            "title": best["title"],
            "source": best["source"],
            "link": best["link"],
            "pubDate": best["pub"],
            "ageHours": best.get("ageH"),
            "summary": summary,
        })
        print(f"[12선] {len(picks):2d}. {country}/{sector} ← {best['source'] or '?'}")

    if len(picks) < 8:
        print(f"[12선] 후보가 {len(picks)}건뿐입니다 — 기사 대신 이 상태를 보고합니다.")
        picks  # 그대로 남긴다(빈손보다 낫다)

    md = [
        f"# 전체 산업 데일리 12선 후보 — {target.isoformat()} 아침용",
        "",
        f"- 생성: {kst_now().strftime('%Y-%m-%d %H:%M')} KST (GitHub Actions)",
        f"- 후보: {len(picks)}건 / 12슬롯",
        "- 쓰는 법: 피클 예약 작업(🗞️ 국가별 산업 데일리 12선)이 이 목록에서 카드 12장을 고르고,",
        "  숫자·1차 출처는 정부 발표·거래소·공시로 다시 확인한 뒤 발행합니다.",
        "",
    ]
    for p in picks:
        md.append(f"## {p['no']}. [{p['country']} · {p['sector']}] {p['title']}")
        md.append("")
        md.append(f"- 언론사: {p['source'] or '확인 안 됨'}"
                  f"{'' if p.get('verifiedSource') else ' (대표 언론 아님 — 원문 확인 필요)'}"
                  f" · 게시: {p['pubDate'] or '확인 안 됨'} (약 {p['ageHours']}시간 전)")
        md.append(f"- 링크: {p['link']}")
        md.append(f"- 요약: {p['summary'] or '(요약 없음 — 제목만 확인됨)'}")
        md.append("")

    out_md = "\n".join(md) + "\n"
    if args.dry_run:
        print(out_md[:4000])
        return 0

    os.makedirs(OUT_DIR, exist_ok=True)
    base = os.path.join(OUT_DIR, target.isoformat())
    with open(base + ".md", "w", encoding="utf-8") as f:
        f.write(out_md)
    with open(base + ".json", "w", encoding="utf-8") as f:
        json.dump({"date": target.isoformat(), "generatedAt": kst_now().isoformat(timespec="seconds"),
                   "picks": picks}, f, ensure_ascii=False, indent=1)
        f.write("\n")

    today = kst_now().strftime("%Y-%m-%d")
    for p in picks:
        seen[p["link"]] = today
    state["seen"] = seen
    save_state(state)
    print(f"[12선] 저장: reports/industry-daily/{target.isoformat()}.md ({len(picks)}건)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
