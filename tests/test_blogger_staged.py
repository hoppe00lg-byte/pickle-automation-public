#!/usr/bin/env python3
"""출력 상한이 작은 엔진에서도 한 편이 완성되는지 — 나눠 쓰기 경로 전체 검증(모델은 가짜).

  python3 tests/test_blogger_staged.py

한 번에 쓰기 호출이 잘려(finish_reason=length) 실패하면 generate() 가
작은 호출 3회(메타·본문 앞·본문 뒤) → 분량 보강 → 팩트체크 순서로 넘어가고,
최종 글이 품질 게이트(표 2개·팁 3개·H2 5개·2,400자)를 통과하는지 본다.
"""
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import auto_publish_blogger as A  # noqa: E402

BLOG = next(b for b in A.BLOGS if b["id"] == "easymoneyeasyfund")

PARA = ("연말정산 미리보기는 홈택스에서 11월부터 확인할 수 있습니다. 예상 세액과 공제 항목이 한 화면에 나옵니다. "
        "숫자를 고치면 결과가 바로 바뀌므로 조건을 바꿔 가며 비교하면 됩니다. 총급여 5,000만 원 직장인이라면 "
        "의료비 200만 원, 교육비 300만 원, 월세 600만 원을 넣어 예상 세액이 얼마나 줄어드는지 직접 볼 수 있습니다. ")


def sec(title: str, table: bool = False) -> str:
    body = f"## {title}\n\n" + PARA * 2 + "\n\n" + PARA
    if table:
        body += ("\n\n| 항목 | 기준 | 공제율 |\n|---|---|---|\n| 의료비 | 총급여 3% 초과 | 15% |\n"
                 "| 교육비 | 한도 900만 원 | 15% |\n| 월세 | 총급여 25% 이하 | 17% |\n")
    body += "\n> ✔ 그래서 생활에서는 = 카드 사용액을 12월에 몰아 쓰지 말고 연중 나눠 확인합니다.\n"
    return body


META = {
    "title": "연말정산 미리보기 방법 2026, 공제 항목별 예상 세액 확인 순서",
    "meta_description": ("연말정산 미리보기 방법을 찾는다면 홈택스에서 11월부터 공제 항목별 예상 세액을 확인하세요. "
                         "2026년 달라진 공제 한도와 계산 방식을 숫자로 정리했고, 12월 31일까지 쓴 카드 사용액이 "
                         "어떻게 반영되는지도 확인할 수 있습니다."),
    "labels": ["연말정산", "절세", "재테크"],
    "summary3": ["홈택스 연말정산 미리보기는 11월부터 열립니다.",
                 "의료비·교육비·월세 공제는 총급여 기준이 있습니다.",
                 "12월 31일까지 쓴 카드·현금영수증이 2026년 공제에 들어갑니다."],
    "cover": ["11월부터 확인", "공제 3종", "12월 31일 마감"],
    "image_alt": "홈택스 연말정산 미리보기 화면",
    "internal_topic": "",
    "faq": [{"q": f"연말정산 미리보기 질문 {i}는 무엇인가요?", "a": PARA} for i in range(5)],
    "source_indices": [1],
}

BODY1 = ("연말정산 미리보기 방법은 홈택스 로그인 뒤 '편리한 연말정산'에서 확인합니다. " + PARA + "\n\n"
         + sec("미리보기 화면에서 먼저 볼 숫자") + "\n\n" + sec("공제 항목별 기준", table=True) + "\n\n"
         + sec("자료로 확인한 계산 예시"))

BODY2 = sec("예를 들어 총급여 5,000만 원이라면", table=True) + "\n\n" + sec("놓치기 쉬운 예외") + "\n\n" \
         + "## 오늘 바로 해볼 세 가지\n\n" + PARA * 2

calls: list[str] = []


def fake_call_model(prompt: str, max_output_tokens: int = 4200, json_mode: bool = True,
                    temperature: float = 0.85):
    if prompt.startswith("당신은 한국에서 블로그 7곳을"):
        calls.append("main")
        # 무료 엔진이 1,500토큰에서 잘리는 상황
        raise A.GeminiError("Groq 글 생성 실패: 모든 모델 시도 실패: pollinations:openai-fast 출력이 "
                            "max_tokens(4200)에서 잘려 JSON 이 incomplete — 다음 모델로")
    if "본문은 다음 단계에서 따로 쓴다" in prompt:
        calls.append("meta")
        return json.dumps(META, ensure_ascii=False), "fake-meta"
    if "본문 앞부분" in prompt:
        calls.append("body1")
        return json.dumps({"body_markdown": BODY1}, ensure_ascii=False), "fake-body1"
    if "본문 뒷부분" in prompt:
        calls.append("body2")
        return json.dumps({"body_markdown": BODY2}, ensure_ascii=False), "fake-body2"
    if "모자란다" in prompt:            # expand_body
        calls.append("expand")
        return json.dumps({"sections": [{"heading": "마무리 점검", "body_markdown": "## 마무리 점검\n\n" + PARA * 3}]},
                          ensure_ascii=False), "fake-expand"
    if prompt.startswith("너는 팩트체커다"):
        calls.append("fact")
        return json.dumps({"unsupported": []}, ensure_ascii=False), "fake-fact"
    raise AssertionError("예상하지 못한 호출: " + prompt[:80])


A.call_model = fake_call_model
pool = [{"title": "연말정산 공제 항목 안내", "url": "https://www.nts.go.kr/x", "source": "국세청",
         "published": "2026-12-01", "excerpt": "의료비는 총급여 3% 초과분의 15%, 교육비 한도 900만 원, "
                                               "월세는 총급여 25% 이하 17%, 홑택스 미리보기 11월."}]
data, model, problems = A.generate(BLOG, pool, [], keyword="연말정산 미리보기 방법")

ok = True


def check(cond, msg, detail=""):
    global ok
    if cond:
        print(f"  ✓ {msg}")
    else:
        print(f"  ✗ {msg} {detail}")
        ok = False


body = data.get("body_markdown") or ""
print("호출 순서:", calls)
check(data.get("_staged") is True, "한 번에 쓰기 실패 → 나눠 쓰기로 전환")
check(calls[:4] == ["main", "meta", "body1", "body2"], "메타·본문 앞·본문 뒤 3회 호출", calls)
check("연말정산 미리보기 방법" in data["title"], "제목에 타깃 검색어")
check(A.count_tables(body) >= 2, f"비교표 {A.count_tables(body)}개")
check(A.count_tips(body) >= 2, f"팁 박스 {A.count_tips(body)}개")
check(len(A.sections_of(body)) >= 5, f"H2 {len(A.sections_of(body))}개")
check(A.count_chars_no_space(body) >= 2350, f"본문 {A.count_chars_no_space(body)}자")
check(len(data.get("faq") or []) == 5, "FAQ 5개")
check(not problems, "품질 게이트 통과", problems)
check("application/ld+json" in A.build_content(BLOG, {**data, "_sources": [], "_internal": None}, None, "x"),
      "발행 본문에 JSON-LD")

print("[2] 팩트체크 지적(금액) → 그 문장만 교정하고 발행 통과")
BAD = "의료비 200만 원을 넣으면 예상 세액이 30만 원 줄어듭니다."
GOOD = "의료비를 넣으면 예상 세액이 얼마나 줄어드는지 바로 보입니다."
seen = {"facts": 0, "repair": 0}


def fake2(prompt: str, max_output_tokens: int = 4200, json_mode: bool = True, temperature: float = 0.85):
    if prompt.startswith("너는 팩트체커다"):
        seen["facts"] += 1
        bads = [BAD] if seen["facts"] == 1 else []
        return json.dumps({"unsupported": bads}, ensure_ascii=False), "fake-fact"
    if prompt.startswith("너는 팩트체커가 지적한 문장만"):
        seen["repair"] += 1
        return json.dumps({"rewrites": [{"old": BAD, "new": GOOD}]}, ensure_ascii=False), "fake-repair"
    if "본문 앞부분" in prompt:
        return json.dumps({"body_markdown": BODY1 + "\n\n" + BAD}, ensure_ascii=False), "fake-body1"
    return fake_call_model(prompt, max_output_tokens=max_output_tokens, json_mode=json_mode,
                          temperature=temperature)


A.call_model = fake2
data2, _m, probs2 = A.generate(BLOG, pool, [], keyword="연말정산 미리보기 방법")
check(seen["repair"] == 1, "지적된 문장 교정 호출 1회", seen)
check(GOOD in data2["body_markdown"] and BAD not in data2["body_markdown"], "교정문이 본문에 반영")
check(seen["facts"] == 2, "교정 후 재검사 1회", seen)
check(not probs2, "교정 뒤 품질 게이트 통과", probs2)

print("결과:", "OK" if ok else "FAIL")
raise SystemExit(0 if ok else 1)
