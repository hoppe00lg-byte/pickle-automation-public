#!/usr/bin/env python3
"""generate_webnovel_drafts.py 배선 검증 — 실제 Groq 대신 가짜 응답을 끼워 넣는다.

확인하는 것: 프롬프트 생성 → JSON 파싱 → 장면 3개 조립 → 분량 채우기 → 요약 → 파일 저장
→ 상태 파일 갱신(또는 --dry-run에서 미갱신) → 점검 경고.

  python3 tests/test_webnovel_pipeline.py
"""
import base64
import io
import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import llm_client  # noqa: E402
import generate_webnovel_drafts as g  # noqa: E402

CALLS = []


def fake_scene_text(chars: int) -> str:
    unit = ("세아는 손잡이를 쥔 채 계단에 멈춰 섰다. 폰 화면이 꺼지고 다시 켜졌다.\n\n"
            "\"건배사는 짧게 할게요.\" 그가 말했다. 노래방 기계가 다음 곡 번호를 세었다.\n\n")
    out = ""
    while len(out) < chars:
        out += unit
    return out[:chars]


def fake_urlopen(req, timeout=None):
    body = json.loads(req.data.decode("utf-8"))
    prompt = body["messages"][0]["content"]
    CALLS.append(body["model"])
    if "장면 3개로" in prompt or "설계만 하라" in prompt:
        content = json.dumps({"scenes": [
            {"no": 1, "beats": "결혼식장 앞에서 돌아선다", "goal": "미련", "tension": "답장", "facts": ["십만 원", "오후 한 시"]},
            {"no": 2, "beats": "송년회 노래방", "goal": "이름", "tension": "한 곡", "facts": ["건배사", "2차"]},
            {"no": 3, "beats": "이모의 마지막 국수", "goal": "정리", "tension": "다음 화", "facts": ["국수", "새벽 두 시"]},
        ], "ended_facts": ["세아는 결혼식에 가지 않았다"]}, ensure_ascii=False)
    elif "다음 화를 이어 쓰는 사람" in prompt or "author_note" in prompt:
        content = json.dumps({"summary": "세아는 결혼식장 앞에서 돌아섰다.\n이모가 마지막 국수를 끓였다.",
                              "next_title": "계좌번호", "next_plan": "십만 원의 행방과 답장",
                              "author_note": "이번 화는 돌아서는 하루였습니다."}, ensure_ascii=False)
    elif "덧붙여라" in prompt:
        content = fake_scene_text(600)
    else:
        m = re.search(r"(\d+)~(\d+)자", prompt)
        target = int(m.group(1)) + 40 if m else 1800
        content = fake_scene_text(target)
    data = json.dumps({"choices": [{"message": {"content": content}}],
                       "usage": {"prompt_tokens": 2100, "completion_tokens": 1500}}, ensure_ascii=False).encode()
    return io.BytesIO(data)


class FakeResp(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


def main() -> int:
    llm_client.urllib.request.urlopen = lambda req, timeout=None: FakeResp(fake_urlopen(req).read())
    ok = True

    # 1) 짧은 작품(3,000~4,000자) — dry-run이면 상태 파일이 그대로여야 한다
    before = json.loads((ROOT / "webnovel/1254940/state.json").read_text(encoding="utf-8"))
    res = g.generate("1254940", dry_run=True)
    path = ROOT / res["path"]
    text = path.read_text(encoding="utf-8")
    chars = res["chars"]
    print(f"· 1254940 {res['ep']}화: {chars}자, 문제 {res['problems']}, 파일 {path.name}")
    if not (3000 <= chars <= 4000 + 200):
        print("  ✗ 분량이 목표 밖"); ok = False
    if "작가의 말" not in text:
        print("  ✗ 작가의 말 누락"); ok = False
    if "youtu.be/Aix0uxAjrjM" not in text:
        print("  ✗ OST 링크 누락(2화 ost)"); ok = False
    after = json.loads((ROOT / "webnovel/1254940/state.json").read_text(encoding="utf-8"))
    if before.get("last_episode") != after.get("last_episode"):
        print("  ✗ dry-run인데 상태가 바뀜"); ok = False
    path.unlink()

    # 2) 긴 작품(4,500~5,500자) — 상태 갱신 확인
    res = g.generate("1253775", dry_run=False)
    path = ROOT / res["path"]
    st = json.loads((ROOT / "webnovel/1253775/state.json").read_text(encoding="utf-8"))
    print(f"· 1253775 {res['ep']}화: {res['chars']}자, 문제 {res['problems']}, 다음 {st['next']}")
    if st.get("last_episode") != res["ep"]:
        print("  ✗ 상태 last_episode 미갱신"); ok = False
    if not st["next"].get("plan"):
        print("  ✗ 다음 화 계획 미갱신"); ok = False
    if not (4500 <= res["chars"] <= 5800):
        print("  ✗ 분량이 목표 밖"); ok = False
    path.unlink()

    # JSON에 상태 원복
    (ROOT / "webnovel/1253775/state.json").write_text(
        json.dumps(json.loads(Path(__file__).with_name("state-1253775.json").read_text(encoding="utf-8")),
                   ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    # 3) 금지어 검사
    pii_sample = base64.b64decode("7J207KKF6re8IOyCrOyepeydtCDrsLHshJ3rj5nsl5DshJwg7J287ZWY64ukLg==").decode("utf-8")
    probs = g.check_body(pii_sample + " 지금부터 알아보겠습니다.", {"length": {"min": 10, "max": 9999}})
    if not any("금지어" in p for p in probs) or not any("상투적" in p for p in probs):
        print(f"  ✗ 금지어/상투어 검사 실패: {probs}"); ok = False

    print("모델 호출 순서:", CALLS)
    print("결과:", "통과" if ok else "실패")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
