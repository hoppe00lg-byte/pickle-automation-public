#!/usr/bin/env python3
"""구글 블로그 '디노 4대 기능' 반영 검증 — 실제 API 없이 돈다.

  python3 tests/test_blogger_dino.py

확인하는 것
  1) 상단 3줄 요약 박스가 본문 첫 H2 **앞**에 들어간다(요약이 비면 본문 문장으로 3줄을 채운다)
  2) 대표 썸네일 카피 3줄이 흰색·노랑·빨강으로 그려지고 색 이름을 베낀 줄은 버린다
  3) 이미지 호스팅이 없으면 같은 3색 카피를 HTML 커버로 그린다
  4) 빈집(롱테일) 검색어 고르기가 이미 쓴 검색어를 피하고 수식어 붙은 긴 검색어를 고른다
"""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import auto_publish_blogger as ab  # noqa: E402

ok = True


def check(name: str, cond: bool, detail: str = "") -> None:
    global ok
    print(("  ✓ " if cond else "  ✗ ") + name + (f" — {detail}" if detail and not cond else ""))
    if not cond:
        ok = False


BLOG = {"id": "briefpicks", "domain": "briefpicks.blogspot.com", "name": "Brief Picks", "language": "ko",
        "labels": ["직구"], "tool": ("환율 시판", "https://insightbriefnews.com/market.html")}

DATA = {
    "title": "해외직구 관세 납부 방법, 15만 원 넘으면 달라집니다",
    "body_markdown": "## 첫 절\n\n관세는 150달러를 넘길 때 붙습니다. 계산기는 관세청 기준을 씁니다.\n\n## 둘째 절\n\n두 번째 절 본문입니다.",
    "summary3": ["150달러 넘으면 관세", "납부는 10일 이내", "계산은 관세청 기준"],
    "cover": ["해외직구 관세", "150달러 기준", "넘으면 납부 10일"],
    "faq": [{"q": "관세는 얼마부터?", "a": "150달러를 넘으면 붙습니다. 기준은 관세청 고시를 봅니다."}],
    "labels": ["직구", "관세"], "meta_description": "요약",
    "fact_check": ["관세 기준 150달러 확인"],
    "_sources": [{"name": "관세청", "date": "2026-12-10", "url": "https://example.com/1"}],
}

# ---------------------------------------------------------------- 1) 3줄 요약 박스
html = ab.build_content(BLOG, DATA, None, "커버")
box_at, h2_at = html.find("바쁜 분을 위한 3줄 요약"), html.find("<h2")
check("3줄 요약 박스가 본문 첫 H2 앞에 있다", 0 <= box_at < h2_at, f"box={box_at} h2={h2_at}")
check("요약 3줄이 모두 본문 HTML 에 있다", all(x in html for x in DATA["summary3"]))
check("요약 박스에 ✔ 표시가 3개", ab.summary_box_html(DATA["summary3"], False).count("✔") == 3)

empty = {k: v for k, v in DATA.items() if k != "summary3"}
filled = ab.ensure_summary3(empty)
check("summary3 이 없으면 본문 문장으로 3줄을 채운다", len(filled) == 3 and all(filled), str(filled))

# ---------------------------------------------------------------- 2) 커버 카피·이미지
lines = ab.cover_lines({"title": "제목", "cover": ["흰색 줄", "노랑 줄", "빨강 줄"]})
check("색 이름만 있는 카피는 버리고 제목으로 채운다", "흰색 줄" not in lines, str(lines))

ab.FONT_BOLD = ["/usr/share/fonts/opentype/noto/NotoSansCJK-Bold.ttc",
                "/usr/share/fonts/truetype/noto/NotoSansCJK-Bold.ttc",
                "/workspace/work/NotoSansKR-Bold.otf"]
ab.DRAFT_DIR = ROOT / "drafts" / "blogger"
card = ab.make_cover(DATA, BLOG)
if card is None:
    print("  · (폰트 없는 환경 — 커버 이미지 생성 검증은 건너뜀)")
else:
    from PIL import Image
    im = Image.open(card).convert("RGB")
    px = list(im.getdata())
    has = {
        "white": any(r > 240 and g > 240 and b > 240 for r, g, b in px),
        "yellow": any(r > 240 and 190 < g < 235 and b < 60 for r, g, b in px),
        "red": any(r > 240 and g < 80 and b < 80 for r, g, b in px),
    }
    check("커버가 1200×675", im.size == (1200, 675), str(im.size))
    check("커버에 흰색·노랑·빨강 3색 카피가 있다", all(has.values()), str(has))
    card.unlink(missing_ok=True)

# ---------------------------------------------------------------- 3) HTML 커버
cover = ab.cover_html(BLOG["name"], DATA["cover"], BLOG["domain"])
check("HTML 커버에 3색이 들어간다",
      all(c in cover for c in ("#ffffff", "#FFD600", "#FF2D2D")))
check("HTML 커버에 블로그 주소가 있다", BLOG["domain"] in cover)

# ---------------------------------------------------------------- 4) 빈집 검색어
def fake_suggest(q, is_en=False):
    table = {
        "해외직구 관세": ["해외직구 관세", "해외직구 관세 얼마부터", "해외직구 관세 납부 방법",
                    "해외직구 관세 계산기", "해외직구"],
        "아마존 직구 배송비": ["아마존 직구 배송비", "아마존 직구 배송비 비교"],
    }
    return table.get(q, [])


real = ab.google_suggest
ab.google_suggest = fake_suggest
state = {"keywords": ["해외직구 관세 납부 방법"]}
kw, cands = ab.pick_niche_keyword({"id": "x", "language": "ko",
                                   "queries": ["해외직구 관세", "아마존 직구 배송비"]}, [], state)
ab.google_suggest = real
check("이미 쓴 검색어는 다시 고르지 않는다", kw and kw != "해외직구 관세 납부 방법", kw)
check("머리말(짧은 검색어)보다 수식어 붙은 긴 검색어를 고른다", len(kw.split()) >= 3, kw)
check("고른 검색어가 state 에 쌓인다", kw in (state.get("keywords") or []), str(state))

print("\n결과:", "통과" if ok else "실패")
sys.exit(0 if ok else 1)
