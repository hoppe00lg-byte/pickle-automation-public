#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""빈집 키워드 로드맵 · 4편 묶음 · 연도 고정 · 주제 중복 · 카피 썸네일 시험(네트워크 없음).

    python3 tests/test_blogger_strategy.py
"""
from __future__ import annotations

import json
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import blogger_strategy as strategy  # noqa: E402
import thumb_copy  # noqa: E402
import auto_publish_blogger as ab  # noqa: E402

FAILED: list[str] = []


def ok(name: str, cond: bool, detail: str = "") -> None:
    print(("  ✓ " if cond else "  ✗ ") + name + (f" — {detail}" if detail and not cond else ""))
    if not cond:
        FAILED.append(name)


def test_roadmap() -> None:
    items = strategy.load_roadmap()
    ok("로드맵 키워드 100개", len(items) == 100, f"{len(items)}개")
    blogs = {b["id"] for b in ab.BLOGS}
    ok("모든 키워드가 실제 블로그 id", all(x["blog"] in blogs for x in items),
       str({x["blog"] for x in items} - blogs))
    ok("키워드 중복 없음", len({x["keyword"] for x in items}) == len(items))
    ok("블로그 7곳 모두 로드맵 보유", {x["blog"] for x in items} == blogs)
    left = strategy.roadmap_for("briefpicks", ["해외직구 관세 면세한도 기준"])
    ok("이미 쓴 키워드는 다시 안 준다", all(x["keyword"] != "해외직구 관세 면세한도 기준" for x in left))


def test_pick_uses_roadmap_first() -> None:
    blog = next(b for b in ab.BLOGS if b["id"] == "jjongfather")
    state: dict = {}
    kw, cands = ab.pick_niche_keyword(blog, [{"title": "x"}], state)
    roadmap_kws = {x["keyword"] for x in strategy.load_roadmap() if x["blog"] == "jjongfather"}
    ok("검색어로 로드맵 키워드를 먼저 쓴다", kw in roadmap_kws, kw)
    ok("쓴 키워드는 state 에 남는다", kw in (state.get("roadmap_used") or []), str(state))
    kw2, _ = ab.pick_niche_keyword(blog, [{"title": "x"}], state)
    ok("두 번째 호출은 다른 로드맵 키워드", kw2 != kw and kw2 in roadmap_kws, kw2)


def test_series() -> None:
    plan = strategy.series_plan("월세 세액공제", "easymoneyeasyfund")
    ok("4편 묶음은 4편", len(plan) == 4)
    ok("각도 순서 = 원인·구별법·혜택/가격·실전대응",
       [p["angle"] for p in plan] == ["원인", "구별법", "혜택/가격", "실전대응"],
       str([p["angle"] for p in plan]))
    ok("모든 편에 키워드와 각도 지시", all("월세 세액공제" in p["prompt_block"] and p["angle"] in p["prompt_block"]
                                          for p in plan))
    ok("편마다 다른 지시문", len({p["prompt_block"] for p in plan}) == 4)


def test_year_lock() -> None:
    hits = strategy.stale_year_hits("2023년 기준으로는 한도가 100만 원이었다. 2026년에는 170만 원이다.")
    ok("2023년 문장을 잡는다", len(hits) == 1 and "2023" in hits[0], str(hits))
    ok("2026년은 잡지 않는다", strategy.stale_year_hits("2026년 한도는 170만 원이다.") == [])
    ok("2024년도 잡는다", strategy.stale_year_hits("2024년 말 기준 제도가 바뀌었다.") != [])
    ok("교정 지시에 올해가 들어간다", "2026" in strategy.stale_year_rewrite_prompt(["2023년 기준"]))
    # 생성 파이프라인의 교정 단계가 문장을 실제로 바꾸는지(모델 대신 가짜 응답)
    data = {"body_markdown": "2023년 기준 한도는 100만 원이었다. 다른 문장이다.",
            "faq": [{"q": "한도?", "a": "2024년 기준 90만 원이다."}], "summary3": ["2024년 기준 90만 원"]}
    real = ab.call_model
    ab.call_model = lambda *a, **k: (json.dumps({"rewrites": [
        {"old": "2023년 기준 한도는 100만 원이었다.", "new": "한도는 예전에 100만 원이었다."},
        {"old": "2024년 기준 90만 원이다.", "new": "한도는 90만 원이다."},
    ]}, ensure_ascii=False), "stub")
    try:
        ab.fix_stale_years(data)
    finally:
        ab.call_model = real
    ok("본문 연도 문장 교체", "2023년" not in data["body_markdown"], data["body_markdown"][:60])
    ok("FAQ 연도 문장 교체", "2024년" not in data["faq"][0]["a"], data["faq"][0]["a"])
    ok("3줄 요약 연도 교체", "2024년" not in data["summary3"][0], data["summary3"][0])


def test_duplicate() -> None:
    old = ["월세 세액공제 서류 3가지, 누락 막는 법"]
    ok("같은 제목은 중복으로 잡는다",
       strategy.duplicate_title("월세 세액공제 서류 3가지, 누락 막는 법", old) == old[0])
    ok("거의 같은 제목도 중복", strategy.duplicate_title("월세 세액공제 서류 3가지 확인법", old) == old[0])
    ok("다른 주제는 통과", strategy.duplicate_title("전기차 보조금 신청 순서", old) == "")
    ok("주제 단어 하나만 겹치면 통과", strategy.duplicate_title("자동차보험 할인 특약", old) == "")


def test_run_series_stubbed() -> None:
    blog = next(b for b in ab.BLOGS if b["id"] == "jjongpapa")
    canned = {"title": "가상자산 과세 시행 시기, 2026년에 달라지는 것", "meta_description": "가상자산 과세 시행 시기와 기준을 정리합니다." * 4,
              "labels": ["가상자산"], "body_markdown": "## 도입\n\n문단이다. " * 30,
              "summary3": ["2026년 시행", "250만 원 공제", "1월 신고"], "cover": ["가상자산 과세", "250만 원", "2026년 시행"],
              "faq": [{"q": "q", "a": "a"}], "image_alt": "x", "fact_check": [], "source_indices": [0]}
    real_model, real_pool = ab.call_model, ab.build_pool
    ab.call_model = lambda *a, **k: (json.dumps(canned, ensure_ascii=False), "stub")
    ab.build_pool = lambda blog: [{"title": "가상자산 과세 기사", "source": "테스트", "published": "2026-12-11",
                                   "url": "https://example.com/a", "excerpt": "가상자산 과세 250만 원 공제"},
                                  {"title": "두 번째 자료", "source": "테스트", "published": "2026-12-11",
                                   "url": "https://example.com/b", "excerpt": "시행 시기"}]
    tmp = Path(tempfile.mkdtemp())
    real_dir = ab.DRAFT_DIR
    ab.DRAFT_DIR = tmp
    try:
        code = ab.run_series(blog, "가상자산 과세 시행 시기", None, {}, {"cursor": 0, "last": {}}, dry=True)
    finally:
        ab.call_model, ab.build_pool, ab.DRAFT_DIR = real_model, real_pool, real_dir
    files = sorted(tmp.rglob("*.json"))
    ok("시리즈 초안 4개 저장", len(files) == 4, str([f.name for f in files]))
    ok("시리즈 초안에 각도 기록", all("series" in json.loads(f.read_text(encoding="utf-8")) for f in files) if files else False)
    ok("시리즈 실행 성공 코드", code == 0, str(code))


def test_thumbnail() -> None:
    tmp = Path(tempfile.mkdtemp())
    a = thumb_copy.render_cover(["월세 세액공제", "최대 170만 원"], tmp / "a.jpg", ratio="16:9")
    b = thumb_copy.render_cover(["전기차 보조금", "12월 31일 마감"], tmp / "b.jpg", ratio="9:16")
    from PIL import Image
    ia, ib = Image.open(a), Image.open(b)
    ok("16:9 크기", ia.size == (1200, 675), str(ia.size))
    ok("9:16 크기", ib.size == (1080, 1920), str(ib.size))
    # 노랑(#FFE600) 글자가 실제로 찍혔는지 — 색이 정확히 같은 픽셀 수로 확인
    colors = ia.convert("RGB").getcolors(maxcolors=1 << 24) or []
    yellow = sum(n for n, px in colors if px[0] > 240 and 220 < px[1] < 240 and px[2] < 30)
    ok("노랑 카피 픽셀이 있다", yellow > 500, str(yellow))
    black = sum(n for n, px in colors if sum(px) < 24)
    ok("검정 외곽선 픽셀이 있다", black > 500, str(black))
    # 같은 규칙이 발행용 make_cover 에도 걸려 있는지
    blog = next(x for x in ab.BLOGS if x["id"] == "briefpicks")
    real_dir = ab.DRAFT_DIR
    ab.DRAFT_DIR = tmp
    try:
        card = ab.make_cover({"title": "해외직구 관세", "body_markdown": "x",
                              "cover": ["해외직구 관세", "150달러", "관부가세"]}, blog)
    finally:
        ab.DRAFT_DIR = real_dir
    ok("발행용 대표 썸네일 생성", bool(card) and Path(card).exists(), str(card))
    if card:
        ok("발행용 썸네일 1200×675", Image.open(card).size == (1200, 675))


if __name__ == "__main__":
    for fn in (test_roadmap, test_pick_uses_roadmap_first, test_series, test_year_lock,
               test_duplicate, test_run_series_stubbed, test_thumbnail):
        print(fn.__name__)
        fn()
    print("\n결과: " + ("통과" if not FAILED else f"실패 {len(FAILED)}건 — {', '.join(FAILED)}"))
    sys.exit(1 if FAILED else 0)
