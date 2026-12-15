#!/usr/bin/env python3
"""초안 JSON 파싱 견고성 검증 — 실제 API 없이 목 서버로 재현한다.

2026-12-10 run 48431766707 에서 easycoinwalk·beadsandstreetskorea 가
`초안 JSON 파싱 실패: JSON 없음`으로 실패한 상황을 그대로 흉내 낸다:
  1) JSON 강제(response_format) 요청을 모델이 400 json_validate_failed 로 거절
  2) 강제를 푼 재시도에서 모델이 JSON 이 아니라 산문을 응답
  3) 그 산문을 파서가 그대로 받아 실패 (예전 동작)

지금은 llm_client 가 산문 응답을 성공으로 돌려주지 않고 다음 모델로 넘어가야 한다.

  python3 tests/test_json_robustness.py
"""
import json
import os
import sys
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import llm_client  # noqa: E402

ok = True


def check(name: str, cond: bool, detail: str = "") -> None:
    global ok
    print(("  ✓ " if cond else "  ✗ ") + name + (f" — {detail}" if detail and not cond else ""))
    if not cond:
        ok = False


# ---------------------------------------------------------------- 1) extract_json 단위 검증
VALID = {"title": "제목", "body_markdown": "## 소제목\n\n본문 문단입니다.", "faq": [{"q": "질문", "a": "답"}]}


def expect_json(name: str, text: str, want: str | None = "body_markdown") -> None:
    try:
        got = llm_client.extract_json(text)
    except Exception as exc:  # noqa: BLE001
        check(name, want is None, f"예외: {exc}")
        return
    check(name, want is not None and want in got, f"얻은 키: {list(got)}")


print("[1] extract_json")
expect_json("깨끗한 JSON", json.dumps(VALID, ensure_ascii=False))
expect_json("코드펜스(```json)", "```json\n" + json.dumps(VALID, ensure_ascii=False) + "\n```")
expect_json("펜스 + 앞뒤 산문",
            "물론입니다. 아래가 초안입니다.\n```json\n" + json.dumps(VALID, ensure_ascii=False) + "\n```\n도움이 되었길 바랍니다.")
expect_json("산문만 있는 응답(앞에 { 없음)", "Here is the article you asked for. It has no JSON at all.", want=None)
expect_json("빈 응답", "   ", want=None)

# 문자열 안에 이스케이프 안 된 줄바꿈(제어문자) — qwen 이 자주 내는 형태
raw_ctrl = '{"title": "제목", "body_markdown": "## 소제목\n\n본문 문단입니다.", "faq": [{"q": "질문", "a": "답"}]}'
expect_json("문자열 안 생 줄바꿈(제어문자)", raw_ctrl)

# 쉼표 뒤 닫는 괄호
expect_json("쉼표 후 닫는 괄호", '{"title": "제목", "body_markdown": "## 소제목\\n\\n본문", }')

# 파이썬 리터럴
expect_json("True/None 리터럴", '{"title": "제목", "body_markdown": "본문", "ok": True, "x": None}')

# 잘린 JSON 은 성공하면 안 된다
truncated = json.dumps(VALID, ensure_ascii=False)[:60]
try:
    llm_client.extract_json(truncated)
    check("잘린 JSON 은 실패해야 함", False)
except Exception:  # noqa: BLE001
    check("잘린 JSON 은 실패해야 함", True)

# ---------------------------------------------------------------- 2) 목 서버로 콜백 동작 검증
HITS: dict[str, list[dict]] = {}


class Handler(BaseHTTPRequestHandler):
    def do_POST(self):  # noqa: N802
        n = int(self.headers.get("Content-Length", 0))
        body = json.loads(self.rfile.read(n).decode("utf-8"))
        model = body.get("model", "?")
        HITS.setdefault(model, []).append(body)

        def send(code: int, payload: dict) -> None:
            data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        if model == "qwen/qwen3.8-27b":
            if body.get("response_format"):
                # Groq 이 JSON 강제를 문법 문제로 거절하는 경우
                send(400, {"error": {"type": "invalid_request_error", "code": "json_validate_failed",
                                     "message": "Failed to validate JSON. Please adjust your prompt."}})
                return
            # 강제를 풀자 산문 기사를 써 버리는 경우(실패 run 의 실제 형태)
            send(200, {"choices": [{"message": {"content": "Here is the article you asked for. "
                                                           "It runs for 1,200 words and contains no JSON object."},
                                    "finish_reason": "stop"}],
                       "usage": {"prompt_tokens": 400, "completion_tokens": 300}})
            return
        if model == "openai/gpt-oss-20b":
            send(200, {"choices": [{"message": {"content": json.dumps(VALID, ensure_ascii=False)},
                                    "finish_reason": "stop"}],
                       "usage": {"prompt_tokens": 400, "completion_tokens": 500}})
            return
        if model == "openai/gpt-oss-120b":
            # 잘린 응답(종료사유 length) — 성공으로 돌려주면 안 된다
            send(200, {"choices": [{"message": {"content": '{"title": "제목", "body_markdown": "## 소제목'},
                                    "finish_reason": "length"}],
                       "usage": {"prompt_tokens": 400, "completion_tokens": 999}})
            return
        send(404, {"error": {"message": "unknown model"}})

    def log_message(self, *a):  # 조용히
        pass


srv = HTTPServer(("127.0.0.1", 0), Handler)
port = srv.server_address[1]
threading.Thread(target=srv.serve_forever, daemon=True).start()

os.environ.update({
    "GROQ_API_KEY": "test-key",
    "GROQ_BASE_URL": f"http://127.0.0.1:{port}",
    "GROQ_MODEL": "qwen/qwen3.8-27b",
    "OPENROUTER_API_KEY": "",
    "GROQ_TPM": "8000",
})
# GROQ_BASE 는 모듈 import 시점에 읽히므로 목 서버 주소로 직접 바꿔 준다.
llm_client.GROQ_BASE = f"http://127.0.0.1:{port}"

print("[2] call_llm — 400 json_validate_failed → 산문 → 다음 모델")
try:
    text, model = llm_client.call_llm("테스트 프롬프트", max_output_tokens=1000, json_mode=True,
                                      purpose="blog", model_chain=["qwen/qwen3.8-27b", "openai/gpt-oss-20b"])
    parsed = llm_client.extract_json(text)
    check("JSON 이 아닌 응답을 성공으로 돌려주지 않음", "body_markdown" in parsed, f"model={model}")
    check("다음 모델로 넘어감", model == "openai/gpt-oss-20b", f"model={model}")
except Exception as exc:  # noqa: BLE001
    check("call_llm JSON 확보", False, str(exc))

qwen_hits = HITS.get("qwen/qwen3.8-27b", [])
check("qwen 재시도 순서(강제 2회 → 강제 해제 + JSON 지시)", len(qwen_hits) == 4, f"{len(qwen_hits)}회")
if len(qwen_hits) >= 4:
    check("1·2차는 response_format 유지", all(h.get("response_format") for h in qwen_hits[:2]))
    check("2차는 온도 낮춤", float(qwen_hits[1].get("temperature", 1)) <= 0.3,
          f"temp={qwen_hits[1].get('temperature')}")
    check("3·4차는 response_format 없이 JSON 전용 지시",
          all(not h.get("response_format") and "JSON 객체 하나만" in h["messages"][0]["content"]
              for h in qwen_hits[2:]))

print("[3] call_llm — 잘린 응답(finish_reason=length)은 실패 처리")
HITS.clear()
os.environ["GROQ_MODEL"] = "openai/gpt-oss-120b"
try:
    text, model = llm_client.call_llm("테스트 프롬프트", max_output_tokens=1000, json_mode=True,
                                      purpose="blog", model_chain=["openai/gpt-oss-120b"])
    check("잘린 응답을 성공으로 돌려주지 않음", False, f"model={model} text={text[:40]}")
except Exception as exc:  # noqa: BLE001
    check("잘린 응답은 오류로 끝남", "모든 모델 시도 실패" in str(exc), str(exc)[:80])

# ---------------------------------------------------------------- 3) 발행 스크립트의 재시도 배선
print("[4] auto_publish_blogger.parse_draft — 산문이면 재시도로 넘김")
import auto_publish_blogger as ab  # noqa: E402

tmp = ROOT / "tests" / "_tmp_raw"
tmp.mkdir(exist_ok=True)
ab.DRAFT_DIR = tmp

data, why = ab.parse_draft("Here is a long English article with no JSON.", {"id": "easycoinwalk"}, 1)
check("산문은 (None, 이유)", data is None and "JSON" in why, f"why={why}")
check("원문을 남김", any((tmp / "_raw").glob("*easycoinwalk-1.txt")), "raw 파일 없음")

data2, why2 = ab.parse_draft(json.dumps(VALID, ensure_ascii=False), {"id": "easycoinwalk"}, 2)
check("정상 JSON 은 통과", data2 is not None and why2 == "")

data3, why3 = ab.parse_draft('{"title": "제목"}', {"id": "easycoinwalk"}, 2)
check("body_markdown 없는 JSON 은 실패 처리", data3 is None and "body_markdown" in why3, f"why={why3}")

for p in (tmp / "_raw").glob("*.txt"):
    p.unlink()
(tmp / "_raw").rmdir()
tmp.rmdir()

srv.shutdown()
print("결과:", "통과" if ok else "실패")
sys.exit(0 if ok else 1)
