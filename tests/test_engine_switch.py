#!/usr/bin/env python3
"""generate_daily_drafts.py 의 엔진 선택(call_model) 검증 — 실제 API 호출 없이 라우팅만 본다.

  python3 tests/test_engine_switch.py
"""
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import llm_client  # noqa: E402
import generate_daily_drafts as gd  # noqa: E402

calls = []


def fake_gemini(*a, **k):
    calls.append("gemini")
    raise gd.GeminiError("HTTP 402: prepaid credits exhausted")


def fake_groq(*a, **k):
    calls.append("groq")
    return "본문", "openai/gpt-oss-20b"


gd.call_gemini = fake_gemini
llm_client.call_llm = fake_groq

ok = True

# 1) auto + 둘 다 있음 → Gemini 실패 후 Groq
os.environ.update({"GEMINI_API_KEY": "x", "GROQ_API_KEY": "y"})
os.environ.pop("DRAFTS_ENGINE", None)
calls.clear()
text, model = gd.call_model("p", 1000, ["gemini-x"], purpose="blog")
print("auto:", calls, model)
if calls != ["gemini", "groq"] or model != "openai/gpt-oss-20b":
    print("  ✗ auto 라우팅 실패"); ok = False

# 2) DRAFTS_ENGINE=groq → Gemini 건너뜀
os.environ["DRAFTS_ENGINE"] = "groq"
calls.clear()
gd.call_model("p", 1000, ["gemini-x"], purpose="blog")
print("groq 강제:", calls)
if calls != ["groq"]:
    print("  ✗ groq 강제 실패"); ok = False

# 3) 키가 하나도 없으면 명확한 오류
os.environ.pop("DRAFTS_ENGINE", None)
os.environ.pop("GEMINI_API_KEY", None)
os.environ.pop("GROQ_API_KEY", None)
try:
    gd.call_model("p", 1000, ["gemini-x"], purpose="blog")
    print("  ✗ 키 없음인데 통과"); ok = False
except gd.GeminiError as exc:
    print("키 없음:", exc)

# 4) Gemini 실패 + Groq 없음 → Gemini 오류 그대로
os.environ.update({"GEMINI_API_KEY": "x"})
try:
    gd.call_model("p", 1000, ["gemini-x"], purpose="blog")
    print("  ✗ Gemini만 있는데 통과"); ok = False
except gd.GeminiError:
    print("Gemini만 있음: GeminiError 전달")

print("결과:", "통과" if ok else "실패")
sys.exit(0 if ok else 1)
