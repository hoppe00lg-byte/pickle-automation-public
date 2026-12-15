#!/usr/bin/env python3
"""유튜브 초안 최종 검사 — 워크플로우 마지막 단계에서 초안이 발행 가능한 형태인지 본다.

통과 기준(하드): 장면 수·분량·필수 파일·금지 문자열·영상 길이.
권장(소프트): 결과를 ⚠️ 로 출력만 하고 종료 코드에는 영향 없음.

사용법: python3 scripts/check_youtube_drafts.py --date 2026-11-26 --only all
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import yt_common as Y  # noqa: E402


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--date", default=Y.today_kst())
    ap.add_argument("--only", default="all", choices=["all", "shorts", "longform"])
    args = ap.parse_args()

    root = Y.YT_DIR / args.date
    hard: list[str] = []
    soft: list[str] = []

    if args.only != "longform":
        d = Y.read_json(root / "shorts-info" / "draft.json")
        if not d:
            hard.append("shorts-info/draft.json 없음")
        else:
            scenes = d.get("scenes") or []
            chars = sum(Y.count_chars_no_space(s.get("narration", "")) for s in scenes)
            print(f"[쇼츠] 장면 {len(scenes)}개 · 나레이션 {chars}자 · 제목 {d.get('title', '')[:50]}")
            print(f"       결론 카드: {d.get('hook_card', '')}")
            if len(scenes) < 22:
                hard.append(f"쇼츠 장면 {len(scenes)}개(22개 이상 필요)")
            if chars < 205:
                hard.append(f"쇼츠 나레이션 {chars}자(205자 이상 필요)")
            if not (d.get("hook_card") or "").strip():
                hard.append("쇼츠 hook_card 비어 있음")
            if len(d.get("hashtags") or []) < 3:
                soft.append("쇼츠 해시태그 3개 미만")
            v = Y.find_violations(d)
            if v:
                hard.append("쇼츠 금지 문자열: " + ", ".join(v))
            m = Y.read_json(root / "shorts-info" / "render-meta.json")
            if m:
                print(f"[쇼츠] 렌더 {m.get('total_seconds')}초 · {m.get('timing_mode')} · "
                      f"{m.get('mp4_bytes', 0) / 1e6:.1f}MB")
                secs = m.get("total_seconds") or 0
                if not (38 <= secs <= 72):
                    soft.append(f"쇼츠 길이 {secs}초 — 45~55초 목표 범위를 벗어남")
            else:
                soft.append("render-meta.json 없음(렌더 단계 미실행?)")
            for f in ("subtitles.ass", "image-prompts.json", "title-caption.txt", "shorts.mp4"):
                if not (root / "shorts-info" / f).exists():
                    hard.append(f"shorts-info/{f} 없음")
            prompts = Y.read_json(root / "shorts-info" / "image-prompts.json", {}) or {}
            cuts = prompts.get("cuts") or []
            if len(cuts) != len(scenes):
                hard.append(f"이미지 프롬프트 {len(cuts)}개 ≠ 장면 {len(scenes)}개")

    if args.only != "shorts":
        d = Y.read_json(root / "longform-history" / "draft.json")
        if not d:
            hard.append("longform-history/draft.json 없음")
        else:
            chs = d.get("chapters") or []
            chars = sum(c.get("chars", 0) for c in chs) + Y.count_chars_no_space(d.get("hook", ""))
            print(f"[롱폼] {len(chs)}챕터 · {chars}자 · 태그 {len(d.get('tags') or [])}개 · "
                  f"제목 {d.get('title', '')[:50]}")
            if len(chs) < 4:
                hard.append(f"롱폼 챕터 {len(chs)}개(4개 이상 필요)")
            if chars < 3000:
                hard.append(f"롱폼 분량 {chars}자(3,000자 이상 필요)")
            if len(d.get("tags") or []) != 5:
                soft.append(f"롱폼 태그 {len(d.get('tags') or [])}개 — 5개 기준")
            empty = [c["no"] for c in chs if len(c.get("narration", "")) < 300]
            if empty:
                hard.append(f"롱폼 {empty}장 나레이션 부족")
            v = Y.find_violations(d)
            if v:
                hard.append("롱폼 금지 문자열: " + ", ".join(v))
            for f in ("script.md", "description.md", "tags.txt", "image-prompts.json"):
                if not (root / "longform-history" / f).exists():
                    hard.append(f"longform-history/{f} 없음")

    for s in soft:
        print(f"⚠️  {s}")
    if hard:
        for h in hard:
            print(f"::error::{h}")
        return 1
    print("✅ 초안 검사 통과")
    return 0


if __name__ == "__main__":
    sys.exit(main())
