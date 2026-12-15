#!/usr/bin/env python3
"""과거 떡상 소재 재발굴 — 6개월~1년 전 레전드 영상 찾기.

유튜브 내부 검색을 '올해 + 조회수순'으로 돌린 뒤, 업로드 6~12개월 지난 영상 중
소형 채널에서 크게 터진 것만 추린다. 결과는 output/legends.json.
사용: python3 work/trend-radar/legend_radar.py
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import radar_lib as R                                    # noqa: E402
import youtube_radar as Y                                # noqa: E402

SP_YEAR_VIEWS = "CAMSBAgFEAE%3D"     # 올해 + 조회수순 + 동영상
LOW, HIGH = 150 * 24, 400 * 24       # 5~13개월 (경계 여유)


def main() -> int:
    sess = R.session()
    subs = Y.SubsCache(sess)
    out: dict[str, list[dict]] = {}
    for cat, meta in Y.CATEGORIES.items():
        pool: dict[str, dict] = {}
        for q in meta["queries"]:
            p = Y.yt_search(sess, q, SP_YEAR_VIEWS)
            for v in Y.videos_from(p or {}):
                h = v.get("hours")
                if h is None or not (LOW <= h <= HIGH):
                    continue
                if (v.get("views") or 0) < 30_000:
                    continue
                pool[v["video_id"]] = v
            R.polite_sleep(0.4, 0.8)
        # 조회수 큰 순으로 채널 구독자 확인 → 5만 이하만
        cands = sorted(pool.values(), key=lambda v: -(v.get("views") or 0))[:14]
        keep = []
        for v in cands:
            if v.get("channel_id") in Y.OWN_CHANNELS:
                continue
            n, _ = subs.get(v.get("channel_id", ""), v.get("channel", ""))
            if n is not None and n > Y.SMALL_CHANNEL:
                continue
            v = dict(v, subs=n, ratio=round((v.get("views") or 0) / n, 1) if n else None)
            keep.append(v)
        keep.sort(key=lambda v: -(v.get("views") or 0))
        out[cat] = keep[:4]
        print(f"[{cat}] 후보 {len(pool)} → 확인 {len(cands)} → 소형 {len(keep)}")
        for v in keep[:4]:
            print(f"   {v['views']:,}회 · 구독 {v['subs']} · {v['published']} · {v['title'][:45]} · {v['channel']}")
    subs.save()
    (R.OUTPUT_DIR / "legends.json").write_text(json.dumps(out, ensure_ascii=False, indent=1),
                                               encoding="utf-8")
    print("saved", R.OUTPUT_DIR / "legends.json")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
