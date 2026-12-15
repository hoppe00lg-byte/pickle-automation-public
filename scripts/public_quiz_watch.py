#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""public_quiz_watch.py — 공공기관·지자체·공기업 퀴즈/이벤트 새 소식 감시.

로그인·본인인증 없이 이름과 연락처만으로 참여할 수 있는 이벤트 후보를 **찾기만** 합니다.
응모는 하지 않습니다(사람이 확인하고 고른 것만 응모).

  python3 scripts/public_quiz_watch.py                 # 새 후보 찾기
  python3 scripts/public_quiz_watch.py --notify        # 새 후보가 있으면 알림
  python3 scripts/public_quiz_watch.py --dry-run       # 상태를 저장하지 않음
  python3 scripts/public_quiz_watch.py --query "퀴즈 이벤트" --days 14

소스: 구글 뉴스 RSS(무료·키 불필요). 지자체·공공기관 보도자료가 기사로 잡히는 것을 이용합니다.
  · 네이버 쇼핑 '무료체험단'은 로그인이 필요해 이 스크립트가 다루지 않습니다(그 부분은 피클/사람).
  · 기사 한 줄로는 응모 자격·마감·폼 주소를 확정할 수 없으므로, 알림에는 제목·언론사·링크만 담고
    판단은 사람이 합니다(추정 금지).

상태: state/quiz-watch.json  {"seen": {"<정규화 제목>": {"title","source","url","firstSeen"}}}
결과: reports/quiz-watch/latest.json · latest.md
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta, timezone

KST = timezone(timedelta(hours=9))
ROOT = os.path.abspath(os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
STATE_PATH = os.path.join(ROOT, "state", "quiz-watch.json")
REPORT_DIR = os.path.join(ROOT, "reports", "quiz-watch")
UA = "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) watch/1.0"
KEEP_DAYS = 180

QUERIES = [
    "퀴즈 이벤트 상품권",
    "퀴즈 이벤트 기프티콘",
    "'O/X 퀴즈' 이벤트 상품권",
    "이벤트 응모 상품권 증정",
    "설문조사 참여 커피 상품권",
    "지자체 이벤트 응모 상품권",
]
NEED_ONE = ("이벤트", "퀴즈", "설문", "응모", "체험단", "이벤트 진행")
REWARD = ("상품권", "기프티콘", "모바일쿠폰", "문화상품권", "온누리", "편의점", "커피",
          "아메리카노", "메가커피", "스타벅스", "배달", "쿠폰", "추첨")
PUBLIC = ("시", "군", "구", "청", "공단", "공사", "재단", "본부", "센터", "공기업", "부", "처",
          "위원회", "공제회", "연구원", "진흥원", "도서관", "소방", "경찰", "국립", "광역시")
DROP = ("마감", "종료", "당첨자", "당첨 결과", "후기", "리뷰", "구인", "채용", "모집 공고 아님")


def kst_now() -> datetime:
    return datetime.now(KST)


def load_state(path: str) -> dict:
    if not os.path.exists(path):
        return {"seen": {}}
    with open(path, encoding="utf-8") as f:
        state = json.load(f)
    if not isinstance(state, dict) or not isinstance(state.get("seen"), dict):
        state = {"seen": {}}
    return state


def save_state(path: str, state: dict) -> None:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = f"{path}.tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(state, f, ensure_ascii=False, indent=2)
        f.write("\n")
    os.replace(tmp, path)


def norm(title: str) -> str:
    return re.sub(r"[\s\W_]+", "", title.lower())


def parse_pub(pub: str) -> float:
    """RSS pubDate 문자열을 정렬용 타임스탬프로. 실패하면 0."""
    from email.utils import parsedate_to_datetime
    try:
        return parsedate_to_datetime(pub).timestamp()
    except Exception:                                       # noqa: BLE001
        return 0.0

def fetch_rss(query: str, days: int, timeout: int = 20) -> list[dict]:
    q = f"{query} when:{days}d" if days > 0 else query
    url = ("https://news.google.com/rss/search?q=" + urllib.parse.quote(q)
           + "&hl=ko&gl=KR&ceid=KR:ko")
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": "application/rss+xml"})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        raw = resp.read(4 * 1024 * 1024 + 1)
    if len(raw) > 4 * 1024 * 1024:
        raise ValueError("response too large")
    root = ET.fromstring(raw)
    out = []
    for item in root.iter("item"):
        title = (item.findtext("title") or "").strip()
        link = (item.findtext("link") or "").strip()
        pub = (item.findtext("pubDate") or "").strip()
        src_el = item.find("source")
        source = (src_el.text or "").strip() if src_el is not None else ""
        if not title or not link:
            continue
        # 구글 뉴스 제목은 "제목 - 언론사" 형태입니다.
        clean = re.sub(r"\s+-\s+[^-]{2,30}$", "", title) if source and title.endswith(source) else title
        out.append({"title": clean, "rawTitle": title, "url": link, "source": source,
                    "published": pub, "query": query})
    return out


def score(item: dict) -> int:
    title = item["title"]
    if any(d in title for d in DROP):
        return -1
    if not any(k in title for k in NEED_ONE):
        return -1
    if not any(k in title for k in REWARD):
        return -1
    s = 1
    if "퀴즈" in title:
        s += 3
    if any(k in title for k in ("상품권", "기프티콘")):
        s += 2
    if any(k in title for k in PUBLIC):
        s += 1
    if "무료" in title or "증정" in title or "추첨" in title:
        s += 1
    return s


def main() -> int:
    ap = argparse.ArgumentParser(description="공공기관 퀴즈·이벤트 새 소식 감시")
    ap.add_argument("--query", action="append", default=[], help="검색어(여러 번 지정 가능)")
    ap.add_argument("--days", type=int, default=7, help="최근 며칠 기사만 볼지(기본 7)")
    ap.add_argument("--min-score", type=int, default=5, help="알릴 최소 점수(기본 5)")
    ap.add_argument("--max-new", type=int, default=12, help="한 회차에 올릴 최대 건수")
    ap.add_argument("--state", default=STATE_PATH)
    ap.add_argument("--notify", action="store_true")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args()

    state = load_state(os.path.expanduser(args.state))
    seen = state["seen"]
    queries = args.query or QUERIES
    items: list[dict] = []
    errors: list[str] = []
    for q in queries:
        try:
            got = fetch_rss(q, args.days)
            items.extend(got)
            print(f"[quiz-watch] '{q}' → {len(got)}건")
        except Exception as exc:                            # noqa: BLE001
            errors.append(f"{q}: {exc}")
            print(f"[quiz-watch] '{q}' 실패: {exc}", file=sys.stderr)

    if not items and errors:
        print("[quiz-watch] 모든 소스가 실패했습니다.", file=sys.stderr)
        return 2

    picked: list[dict] = []
    dedup: dict[str, dict] = {}
    for it in items:
        key = norm(it["title"])
        if not key:
            continue
        if key in dedup:
            continue
        dedup[key] = it
        if key in seen:
            continue
        sc = score(it)
        if sc < args.min_score:
            continue
        it["score"] = sc
        picked.append(it)

    picked.sort(key=lambda x: (-x["score"], -parse_pub(x["published"])))
    picked = picked[:args.max_new]

    now = kst_now()
    for it in picked:
        seen[norm(it["title"])] = {"title": it["title"], "source": it["source"],
                                   "url": it["url"], "firstSeen": now.isoformat(timespec="seconds")}

    # 오래된 기록 정리
    cutoff = (now - timedelta(days=KEEP_DAYS)).isoformat(timespec="seconds")
    state["seen"] = {k: v for k, v in seen.items() if str(v.get("firstSeen", "")) >= cutoff}

    os.makedirs(REPORT_DIR, exist_ok=True)
    report = {"checkedAt": now.isoformat(timespec="seconds"), "days": args.days,
              "queries": queries, "newCount": len(picked), "items": picked, "errors": errors}

    if not args.dry_run:
        save_state(args.state, state)
        with open(os.path.join(REPORT_DIR, "latest.json"), "w", encoding="utf-8") as f:
            json.dump(report, f, ensure_ascii=False, indent=2)
            f.write("\n")
        lines = [f"# 공공기관 퀴즈·이벤트 후보 ({now:%Y-%m-%d %H:%M} KST)", ""]
        if not picked:
            lines.append("새 후보 없음.")
        for i, it in enumerate(picked, 1):
            lines.append(f"{i}. [{it['score']}점] {it['title']}")
            lines.append(f"   · {it['source'] or '출처 미상'} · {it['published'][:16]}")
            lines.append(f"   · {it['url']}")
        if errors:
            lines += ["", "## 실패한 검색어", *[f"- {e}" for e in errors]]
        with open(os.path.join(REPORT_DIR, "latest.md"), "w", encoding="utf-8") as f:
            f.write("\n".join(lines) + "\n")

    if picked and args.notify:
        sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
        import notify                                            # noqa: E402
        lines = []
        for it in picked[:8]:
            lines.append(f"· {it['title']}")
            lines.append(f"  {it['source'] or ''} {it['url']}")
        if len(picked) > 8:
            lines.append(f"… 외 {len(picked) - 8}건")
        lines.append("응모 여부는 직접 확인해 주세요(자동 응모하지 않습니다).")
        print(f"[quiz-watch] 알림: {notify.send('공공기관 퀴즈·이벤트', f'새 후보 {len(picked)}건', lines)}")

    print(f"[quiz-watch] 새 후보 {len(picked)}건 / 검색 {len(queries)}개 / 오류 {len(errors)}개")
    if args.json:
        print(json.dumps({"new": len(picked), "items": picked, "errors": errors}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
