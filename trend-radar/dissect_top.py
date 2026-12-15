#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""dissect_top.py — 레이더 1위 영상 원자료(제목·썸네일·설명·상위 댓글)를 모읍니다.

  python3 trend-radar/dissect_top.py                  # 분야별 1위 + 쇼츠 1위
  python3 trend-radar/dissect_top.py --per-cat 2      # 분야별 2위까지
  python3 trend-radar/dissect_top.py --dry-run        # 어떤 영상을 볼지 출력만

radar-youtube.json 을 읽어 상위 영상을 고르고, dissect_video.py 의 수집 함수로
output/radar-youtube-dissect-YYYY-MM-DD.md 를 만듭니다(API 키·로그인 불필요).
영상 내용 판단(관련성·적용 여부)은 하지 않습니다 — 사람이 이 파일을 보고 판단합니다.
실패한 영상은 건너뛰고 사유를 파일에 남깁니다.
"""
from __future__ import annotations

import argparse
import json
import sys
from datetime import timedelta, timezone
from pathlib import Path
from urllib.parse import parse_qs, urlparse

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import radar_lib as R                                      # noqa: E402
import dissect_video as D                                  # noqa: E402

KST = timezone(timedelta(hours=9))


def vid_of(url: str) -> str:
    try:
        q = parse_qs(urlparse(url).query)
        return (q.get("v") or [""])[0]
    except Exception:                                       # noqa: BLE001
        return ""


def pick(radar: dict, per_cat: int) -> list[dict]:
    out = []
    for cat, videos in (radar.get("categories") or {}).items():
        for v in (videos or [])[:per_cat]:
            vid = vid_of(v.get("url", ""))
            if vid:
                out.append({"video_id": vid, "category": cat, "title": v.get("title", ""),
                            "channel": v.get("channel", ""), "url": v.get("url", "")})
    shorts = radar.get("shorts") or {}
    for cat, videos in (shorts.items() if isinstance(shorts, dict) else []):
        for v in (videos or [])[:1]:
            vid = vid_of(v.get("url", ""))
            if vid:
                out.append({"video_id": vid, "category": f"쇼츠·{cat}", "title": v.get("title", ""),
                            "channel": v.get("channel", ""), "url": v.get("url", "")})
    seen, uniq = set(), []
    for x in out:
        if x["video_id"] in seen:
            continue
        seen.add(x["video_id"])
        uniq.append(x)
    return uniq


def main() -> int:
    ap = argparse.ArgumentParser(description="레이더 1위 영상 원자료 수집")
    ap.add_argument("--per-cat", type=int, default=1)
    ap.add_argument("--limit", type=int, default=8, help="한 번에 볼 최대 영상 수")
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args()

    path = R.OUTPUT_DIR / "radar-youtube.json"
    if not path.exists():
        print("[dissect-top] radar-youtube.json 이 없습니다. 레이더를 먼저 돌리세요.")
        return 2
    radar = json.loads(path.read_text(encoding="utf-8"))
    targets = pick(radar, args.per_cat)[:args.limit]
    if not targets:
        print("[dissect-top] 해부할 영상이 없습니다(후보 0건).")
        return 0
    print(f"[dissect-top] 대상 {len(targets)}편")
    for t in targets:
        print(f"  · [{t['category']}] {t['channel']} — {t['title'][:50]}")
    if args.dry_run:
        return 0

    sess = R.session()
    rows, failed = [], []
    for t in targets:
        try:
            info = D.dissect(sess, t["video_id"])
            info["category"] = t["category"]
            rows.append(info)
            print(f"[dissect-top] {t['video_id']} 수집 완료 (댓글 {len(info.get('comments') or [])})")
        except Exception as exc:                            # noqa: BLE001
            failed.append({"video_id": t["video_id"], "error": str(exc)})
            print(f"[dissect-top] {t['video_id']} 실패: {exc}", file=sys.stderr)

    stamp = str(radar.get("generated_at") or "")[:10]
    if not stamp:
        from datetime import datetime
        stamp = f"{datetime.now(KST):%Y-%m-%d}"
    out_path = R.OUTPUT_DIR / f"radar-youtube-dissect-{stamp}.md"
    lines = [f"# 🔬 떡상 1위 영상 해부 원자료 — {stamp}", "",
             "제목·썸네일·설명·상위 댓글만 모은 원자료입니다. 해석(제목 공식·첫 3초·자막·고정댓글 유도)은 사람이 덧붙입니다.", ""]
    for info in rows:
        lines.append(f"## [{info['category']}] {info['title']}")
        lines.append(f"- 영상: {info['url']}")
        lines.append(f"- 채널: {info['channel']} ({info.get('subs_text', '')}) · 조회 {info.get('views', '')} · {info.get('published', '')}")
        lines.append(f"- 고정댓글: {sum(1 for c in (info.get('comments') or []) if c.get('pinned'))}개 · 댓글 수 표시: {info.get('comment_count', '')}")
        if info.get("thumbnail"):
            lines.append(f"- 썸네일 파일: `{info['thumbnail']}`")
        desc = (info.get("description") or "").strip().replace("\n", " ")
        if desc:
            lines.append(f"- 설명 첫 300자: {desc[:300]}")
        cs = info.get("comments") or []
        if cs:
            lines.append("- 상위 댓글:")
            for c in cs[:6]:
                pin = "📌 " if c.get("pinned") else ""
                lines.append(f"  - {pin}{c.get('author', '')} ({c.get('likes', '')}): {(c.get('text') or '')[:160]}")
        lines.append("")
    if failed:
        lines.append("## 수집 실패")
        lines += [f"- {f['video_id']}: {f['error']}" for f in failed]
    out_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    (R.OUTPUT_DIR / "dissect" ).mkdir(parents=True, exist_ok=True)
    (R.OUTPUT_DIR / "dissect" / f"{stamp}.json").write_text(
        json.dumps(rows, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"[dissect-top] 저장: {out_path} (성공 {len(rows)} / 실패 {len(failed)})")
    return 0 if rows else 3


if __name__ == "__main__":
    raise SystemExit(main())
