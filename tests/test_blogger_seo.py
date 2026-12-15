#!/usr/bin/env python3
"""구글 블로그 SEO 산출물(JSON-LD·제목 검색어·숫자 기계 대조) 검증 — 네트워크 없음.

  python3 tests/test_blogger_seo.py
"""
import json
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import auto_publish_blogger as A  # noqa: E402

ok = True


def check(cond, msg, detail=""):
    global ok
    if cond:
        print(f"  ✓ {msg}")
    else:
        print(f"  ✗ {msg} {detail}")
        ok = False


BLOG = next(b for b in A.BLOGS if b["id"] == "easymoneyeasyfund")
DATA = {
    "title": "연말정산 공제 항목 정리",
    "meta_description": "연말정산 미리보기로 공제 항목을 확인하는 순서와 2026년 달라진 기준을 숫자로 정리했습니다." * 2,
    "body_markdown": "## 절\n\n월급 300만 원이면 8만 원이 늘어납니다.\n",
    "summary3": ["a", "b", "c"],
    "cover": ["a", "b", "c"],
    "faq": [
        {"q": "연말정산 미리보기는 언제 확인하나요?", "a": "홈택스 연말정산 미리보기에서 11월부터 확인할 수 있습니다. 회사 제출은 다음 해 2월입니다."},
        {"q": "공제 항목은 어디서 보나요?", "a": "홈택스 미리보기 화면의 공제 항목별 예상 세액에서 확인합니다. 자료 출처는 국세청 안내입니다."},
    ],
}

print("[1] JSON-LD 구조화 데이터")
html = A.structured_data_html(BLOG, DATA, "https://easymoneyeasyfund.blogspot.com/2026/12/x.html",
                              "https://example.com/cover.jpg")
check('<script type="application/ld+json">' in html, "script 태그로 감싼다")
blob = html.split(">", 1)[1].rsplit("<", 1)[0]
try:
    ld = json.loads(blob)
    check(True, "유효한 JSON")
except Exception as exc:  # noqa: BLE001
    ld = {}
    check(False, "유효한 JSON", exc)
types = [n.get("@type") for n in (ld.get("@graph") or [])]
check(ld.get("@context") == "https://schema.org", "@context = schema.org")
check("Article" in types, "Article 포함", types)
check("FAQPage" in types, "FAQPage 포함", types)
check("BreadcrumbList" in types, "BreadcrumbList 포함", types)
art = next((n for n in ld.get("@graph") or [] if n.get("@type") == "Article"), {})
check(art.get("headline") == DATA["title"], "headline = 제목")
check(bool(art.get("datePublished")) and bool(art.get("author")), "발행일·작성자 있음")
faq_node = next(n for n in ld["@graph"] if n.get("@type") == "FAQPage")
check(len(faq_node["mainEntity"]) == 2, "FAQ 2건이 들어감")
check("</" not in blob.replace("<\\/", ""), "본문에 </ 가 남지 않음(스크립트 조기 종료 방지)")

print("[2] 발행 본문에 구조화 데이터가 붙는다")
content = A.build_content(BLOG, {**DATA, "_sources": [], "_internal": None}, None, "대체 텍스트")
check("application/ld+json" in content, "build_content 결과에 JSON-LD")
check(content.count("바쁜 분을 위한 3줄 요약") == 1, "상단 3줄 요약 박스가 한 번")
check(content.index("3줄 요약") < content.index("목차"), "3줄 요약이 목차보다 위(상단 노출)")
check('name="description"' not in content, "(참고) 메타 설명은 API customMetaData 로 보낸다")

print("[3] 제목에 타깃 검색어")
d = {"title": "연말정산 공제 항목 정리"}
check(A.ensure_keyword_title(d, "연말정산 미리보기 방법") is True, "검색어가 없으면 붙인다")
check(d["title"].startswith("연말정산 미리보기 방법"), "검색어가 제목 앞부분", d["title"])
check(A.ensure_keyword_title(d, "연말정산 미리보기 방법") is False, "이미 있으면 건드리지 않는다")
d2 = {"title": "연말정산 공제 항목 정리"}
check(A.ensure_keyword_title(d2, "공제") is False, "너무 짧은 검색어는 붙이지 않는다")

print("[4] 숫자 기계 대조(엔진 없이)")
pool = [{"title": "유류할증료 13.6% 인하", "excerpt": "8월부터 13.6% 인하. 월 300만 원 기준 45,000원 절감."}]
body = {"body_markdown": "할증료가 13.6% 내렸습니다. 300만 원이면 45,000원이 줄어듭니다. 계산하면 8만 원입니다."}
bad = A.check_numbers(pool, body)
check("8만 원" in bad, "자료에 없는 계산값을 잡는다", bad)
check("13.6%" not in bad, "자료에 있는 비율은 통과", bad)
check("45,000원" not in bad, "자료에 있는 금액은 통과", bad)
check(A.check_numbers([], {"body_markdown": "세 가지로 봅니다. 두 달 걸립니다."}) == [], "단순 개수는 잡지 않는다")

print("[5] 회전에 briefpicks 편입")
ids = [b["id"] for b in A.ROTATION]
check("briefpicks" in ids, "ROTATION 에 briefpicks", ids)
check(len(ids) == 7, "회전 7곳", len(ids))
check(A.BLOGS[-1].get("rotation") is True, "BLOGS 항목도 rotation=True")

print("[6] 키워드 고르기 — 질문·조건형을 앞세운다")
A.google_suggest = lambda q, is_en=False: [q, f"{q} 방법", "관세청에 5천만원치 원두 뜯긴 루리웹 운영자"]
kw, cands = A.pick_niche_keyword({"id": "t", "language": "ko", "queries": ["연말정산 공제"]}, [], {"keywords": []})
check(kw.endswith("방법"), "수식어 붙은 검색어를 고른다", kw)
check("루리웹" not in kw, "주제 밖 헤드라인은 버린다", kw)

print("[7] 주제 필터(must_match) — 비K팝 기사가 1번 자료가 되지 않는다")
beats = next(b for b in A.BLOGS if b["id"] == "beatsandstreetskorea")
check(bool(beats.get("must_match")), "beatsandstreetskorea 에 must_match 있음")
# 2026-12-11 실제로 발행된 기사 — 같은 자료가 다시 들어오면 탈락해야 한다.
timberlake = {
    "title": "Timberlake review – you end up really hoping the scandalised pop star is OK: a four-part profile",
    "excerpt": "Justin Timberlake returns with a four-part profile; the Guardian's pop critic on a career reboot.",
    "source": "The Guardian Music",
}
check(A.passes_must_match(beats, timberlake) is False, "Timberlake 리뷰(비한국 팝)는 탈락")
check(A.passes_must_match(beats, {"title": "2027 BRIT Awards: Take That to Collect Prize",
                                  "source": "Billboard"}) is False, "Billboard 비한국 기사 탈락")
check(A.passes_must_match(beats, {"title": "Glastonbury Festival's Michael Eavis Honored by U.K. Music Publishers",
                                  "source": "Billboard"}) is False, "영국 축제 기사 필터")
for t in ["BTS tops Billboard's year-end Top Tours chart", "K-pop group NewJeans to return as a duo",
          "Netflix sets January release date for K-drama", "K팝 아이돌 그룹 작명 공식은",
          "한국 관광객 2000만 시대", "Seoul winter festival opens on Friday",
          "Stray Kids plays first solo concert in Hong Kong"]:
    check(A.passes_must_match(beats, {"title": t, "source": "연합뉴스"}), f"K팝·한국 기사 통과: {t[:42]}")
check(A.passes_must_match(beats, {"title": "korea culture festival opens", "source": "X"}),
      "대소문자 무관 매칭")
check(A.passes_must_match(beats, {"title": "EXO-KASE Takes 1st Win For Waking Up The City",
                                  "excerpt": "Korean music show win.", "source": "Soompi"}),
      "Soompi(전용 매체)는 예외로 통과")
brief = next(b for b in A.BLOGS if b["id"] == "briefpicks")
check(A.passes_must_match(brief, {"title": "은행 송금 프로모션 이벤트", "source": "매일경제"}) is False,
      "briefpicks 필터 유지(직구 무관 기사 탈락)")
check(A.passes_must_match(brief, {"title": "해외직구 면세한도 200달러 확인법", "source": "연합뉴스"}),
      "briefpicks 직구 기사는 통과")
check(A.passes_must_match({"id": "nofilter"}, {"title": "아무 기사", "source": "X"}),
      "must_match 없는 블로그는 모두 통과")

print("결과:", "OK" if ok else "FAIL")
raise SystemExit(0 if ok else 1)
