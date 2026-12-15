#!/usr/bin/env python3
"""llm_client 의 Groq → OpenRouter 무료 폴백 배선 검증 (실제 API 호출 없음).

  python3 tests/test_openrouter_fallback.py

로컬 목 서버 두 개를 띄워, Groq가 하루 한도(429 TPD)로 막히면
OPENROUTER_API_KEY + meta/muse-ember-1.1:free 로 넘어가는지 본다.
"""
import json
import os
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

hits = {"groq": 0, "openrouter": 0, "pollinations": 0}


def make_handler(kind: str):
    class H(BaseHTTPRequestHandler):
        def do_POST(self):  # noqa: N802
            n = int(self.headers.get("Content-Length", 0))
            body = json.loads(self.rfile.read(n).decode("utf-8"))
            hits[kind] += 1
            if kind == "groq":
                data = json.dumps({
                    "error": {"message": "Rate limit reached for openai/gpt-oss-20b: tokens per day (TPD) exceeded",
                              "code": "rate_limit_exceeded"},
                }, ensure_ascii=False).encode("utf-8")
                self.send_response(429)
            else:
                model = body.get("model")
                if kind == "openrouter":
                    assert model == "meta/muse-ember-1.1:free", model
                else:
                    # 키 없는 폴백(Pollinations) — 경로 /openai 로 오고 모델은 openai-fast
                    assert self.path.endswith("/openai"), self.path
                    assert model == "openai-fast", model
                    assert not self.headers.get("Authorization"), "키 없이 가야 한다"
                # json_mode 요청에는 JSON 으로 답한다(실제 모델과 같은 동작).
                content = json.dumps({"ok": True}) if body.get("response_format") else "OPENROUTER-OK"
                data = json.dumps({
                    "choices": [{"message": {"content": content}}],
                    "usage": {"prompt_tokens": 100, "completion_tokens": 10},
                }, ensure_ascii=False).encode("utf-8")
                self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def log_message(self, *a):
            pass

    return H


def serve(kind):
    srv = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(kind))
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv.server_address[1]


def reset_env(**kw):
    for k in ("GROQ_API_KEY", "OPENROUTER_API_KEY", "GROQ_MODEL", "OPENROUTER_MODEL",
              "OPENROUTER_FALLBACK_MODELS", "GROQ_TPM", "OPENROUTER_TPM", "POLLINATIONS_DISABLE",
              "POLLINATIONS_MODEL", "GEMINI_API_KEY"):
        os.environ.pop(k, None)
    os.environ.update({k: v for k, v in kw.items() if v is not None})


def main() -> int:
    groq_port = serve("groq")
    or_port = serve("openrouter")
    pol_port = serve("pollinations")
    import llm_client

    ok = True

    # 1) Groq 하루 한도 소진 → OpenRouter 무료 모델로 폴백
    reset_env(GROQ_API_KEY="g", OPENROUTER_API_KEY="o", GROQ_TPM="200000", POLLINATIONS_DISABLE="1")
    llm_client.GROQ_BASE = f"http://127.0.0.1:{groq_port}"
    llm_client.OPENROUTER_BASE = f"http://127.0.0.1:{or_port}"
    hits.update(groq=0, openrouter=0, pollinations=0)
    text, model = llm_client.call_llm("테스트 프롬프트", max_output_tokens=800, purpose="blog")
    print("1) TPD 소진 폴백:", hits, model, text)
    if text != "OPENROUTER-OK" or model != "meta/muse-ember-1.1:free" or hits["openrouter"] != 1:
        print("  ✗ 폴백 실패"); ok = False

    # 2) Groq 키가 없고 OpenRouter 키만 있어도 동작
    reset_env(OPENROUTER_API_KEY="o")
    llm_client.OPENROUTER_BASE = f"http://127.0.0.1:{or_port}"
    hits.update(groq=0, openrouter=0)
    text, model = llm_client.call_llm("테스트 프롬프트", max_output_tokens=800)
    print("2) OpenRouter 단독:", hits, model, text)
    if text != "OPENROUTER-OK" or hits["groq"] != 0 or hits["openrouter"] != 1:
        print("  ✗ 단독 동작 실패"); ok = False

    # 3) 어떤 키도 없으면 — 키가 필요 없는 Pollinations 폴백이 받아준다(2026-12-11 추가)
    reset_env()
    llm_client.POLLINATIONS_BASE = f"http://127.0.0.1:{pol_port}"
    hits.update(groq=0, openrouter=0, pollinations=0)
    text, model = llm_client.call_llm("테스트 프롬프트", max_output_tokens=800)
    print("3) 키 없음 → 키 없는 폴백:", hits, model, text)
    if text != "OPENROUTER-OK" or model != "openai-fast" or hits["pollinations"] != 1:
        print("  ✗ 키 없는 폴백 실패"); ok = False

    # 3-1) 폴백까지 꾸면 "엔진 없음" 오류가 나야 한다
    reset_env(POLLINATIONS_DISABLE="1")
    try:
        llm_client.call_llm("x", max_output_tokens=800)
        print("  ✗ 엔진이 하나도 없는데 통과"); ok = False
    except llm_client.LLMError as exc:
        print("3-1) 모든 엔진 꿈:", exc)

    # 4) OPENROUTER_MODEL 로 모델명을 바꿀 수 있다
    reset_env(OPENROUTER_API_KEY="o", OPENROUTER_MODEL="meta/muse-ember-1.1:free")
    llm_client.OPENROUTER_BASE = f"http://127.0.0.1:{or_port}"
    hits.update(groq=0, openrouter=0)
    llm_client.call_llm("x", json_mode=True, max_output_tokens=800)
    print("4) 모델 지정:", hits)

    print("결과:", "OK" if ok else "FAIL")
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
