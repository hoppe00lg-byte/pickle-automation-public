#!/usr/bin/env python3
"""무료 LLM 호출 클라이언트 (Groq 무료 플랜 중심 + OpenRouter 무료 백업, 표준 라이브러리만 사용)

피클(Pickle) 예약 작업이 본문을 쓰지 않도록, 글·대본·원고는 GitHub Actions에서
이 모듈로 미리 만든다. 0원으로 도는 것이 목적이므로 무료 한도 안에서만 호출한다.

무료 한도 (2026-11-30 확인, Groq 공식 rate-limits 문서)
  - openai/gpt-oss-120b : 30 RPM · 1,000 RPD · 8,000 TPM · 200,000 TPD
  - openai/gpt-oss-20b  : 30 RPM · 1,000 RPD · 8,000 TPM · 200,000 TPD
  - qwen/qwen3.8-27b    : 30 RPM · 1,000 RPD · 8,000 TPM · 200,000 TPD
  한도는 **조직(계정) 단위가 아니라 모델 단위**로 따로 잡힌다. 그래서 키를 여러 개
  만들어도 늘지 않고, 모델을 나눠 쓰면 하루 60만 토큰까지 쓸 수 있다.
  → 이 모듈은 "용도별 모델 버킷"을 나눠 쓰는 것을 전제로 만든다.

OpenRouter 무료 백업 (2026-12-09 추가)
  Groq 모델 사슬을 다 쓰고도 실패하면(429·TPD 소진·5xx·키 없음) OpenRouter의
  `meta/muse-ember-1.1:free`(입력 100만 토큰 컨텍스트, 단가 0)로 자동 폴백한다.
  Groq 키가 아예 없고 OpenRouter 키만 있어도 이 모듈은 그대로 동작한다.
  무료 등급이라도 호출 한도가 있으므로 429는 Groq와 같은 방식으로 처리한다.

키 없는 최후 폴백 (2026-12-11 추가 — 구글 블로그 발행 중단 복구)
  Groq 무료 TPD(모델당 20만 토큰)는 웹진·웹소설·집 PC 작업이 같은 키를 나눠 쓰기 때문에
  날마다 오전에 바닥난다(2026-12-10·11 실측: 12시 이전 '한도 소진'으로 6곳 모두 건너뜀).
  GitHub App 에 `workflows` 쓰기 권한이 없어 워크플로에 새 시크릿(OPENROUTER_API_KEY,
  GEMINI_API_KEY)을 넣을 수 없으므로, **키가 필요 없는** Pollinations.AI 텍스트 API를
  마지막 사다리로 둔다(OpenAI 호환 `POST https://text.pollinations.ai/openai`, 익명 등급은
  `openai-fast`/별칭 `openai`). 키 없이 200을 돌려주는 것을 2026-12-11 실측했다.
  Gemini 무료 키(GEMINI_API_KEY)가 환경에 있으면 그 전에 한 번 시도한다(형식이 달라 별도 처리).

환경변수
  GROQ_API_KEY        (선택*) Groq API 키 — 없으면 OpenRouter만으로 돈다
  GROQ_MODEL          (선택) 첫 모델. 기본 openai/gpt-oss-20b
  GROQ_TPM            (선택) 분당 토큰 한도. 기본 8000
  GROQ_BASE_URL       (선택) OpenAI 호환 다른 무료 서버로 바꿀 때
  GROQ_REASONING_EFFORT (선택) gpt-oss 계열 추론 강도 low|medium|high. 기본 low
  OPENROUTER_API_KEY  (선택*) OpenRouter 무료 키 — Groq 폴백용. 둘 중 하나는 필요
  OPENROUTER_MODEL    (선택) 쉼표로 여러 개. 기본 meta/muse-ember-1.1:free
  OPENROUTER_FALLBACK_MODELS (선택) 앞 모델이 막힐 때 쓸 무료 모델 목록(쉼표)
  OPENROUTER_TPM      (선택) OpenRouter 로컬 분당 토큰 가드. 기본 200000(사실상 무제한)
  OPENROUTER_BASE_URL (선택) 기본 https://openrouter.ai/api/v1
  GEMINI_API_KEY      (선택) Google Gemini 무료 키 — 있으면 OpenRouter 다음에 시도
  GEMINI_MODEL        (선택) 기본 gemini-2.5-flash (무료 등급)
  POLLINATIONS_MODEL  (선택) 키 없는 최후 폴백 모델. 기본 openai-fast(별칭 openai)
  POLLINATIONS_DISABLE (선택) 1 이면 키 없는 폴백을 끈다(테스트·격리용)
  POLLINATIONS_BASE_URL (선택) 기본 https://text.pollinations.ai

사용법
  from llm_client import call_llm, extract_json
  text, model = call_llm(prompt, max_output_tokens=3000, json_mode=True)
"""
from __future__ import annotations

import json
import os
import re
import sys
import threading
import time
import urllib.error
import urllib.request

GROQ_BASE = os.environ.get("GROQ_BASE_URL", "https://api.groq.com/openai/v1").rstrip("/")
OPENROUTER_BASE = os.environ.get("OPENROUTER_BASE_URL", "https://openrouter.ai/api/v1").rstrip("/")
POLLINATIONS_BASE = os.environ.get("POLLINATIONS_BASE_URL", "https://text.pollinations.ai").rstrip("/")
GEMINI_BASE = os.environ.get("GEMINI_BASE_URL", "https://generativelanguage.googleapis.com/v1beta").rstrip("/")
DEFAULT_BASE = GROQ_BASE  # 옛 호출부 호환(내부에서만 쓰임)
OPENROUTER_MODEL_DEFAULT = "meta/muse-ember-1.1:free"
POLLINATIONS_MODEL_DEFAULT = "openai-fast"       # 익명 등급에서 열린 유일한 모델(별칭 openai·gpt-oss)
GEMINI_MODEL_DEFAULT = "gemini-2.5-flash"        # 무료 등급

# 용도별 기본 모델 사슬. 앞에서 실패하면 다음 모델로 넘어간다.
MODEL_CHAINS = {
    # 웹소설은 120b 우선, 다음 qwen. 20b는 인물·설정을 어기는 초고가 나와 넣지 않는다(2026-11-30 실측).
    # 120b는 웹진이 하루 200K를 다 쓰는 때가 있어(03:20 KST 실측) qwen 바구니를 2순위로 둔다.
    "webnovel": ["openai/gpt-oss-120b", "qwen/qwen3.8-27b"],
    "blog": ["qwen/qwen3.8-27b", "openai/gpt-oss-20b", "openai/gpt-oss-120b"],   # 구글 블로그 — 웹진(120b)과 바구니를 나눔
    "script": ["qwen/qwen3.8-27b", "openai/gpt-oss-20b", "openai/gpt-oss-120b"],
    "default": ["openai/gpt-oss-20b", "openai/gpt-oss-120b", "qwen/qwen3.8-27b"],
}

TPM = float(os.environ.get("GROQ_TPM", "8000"))           # Groq 모델별 분당 토큰 한도(무료)
OPENROUTER_TPM = float(os.environ.get("OPENROUTER_TPM", "200000"))  # OpenRouter 로컬 가드
TPM_MARGIN = 500                                   # 헤더·계산 오차 여유
MAX_OUT = 6000                                     # 한 번에 요청할 출력 상한
# Cloudflare가 python-urllib 기본 UA를 403(error code: 1010)으로 막아서 명시한다(웹진 스크립트와 같은 값).
UA = "Mozilla/5.0 (compatible; pickle-automation/1.0; +https://insightbriefnews.com)"
_WINDOW: dict[str, list[tuple[float, int]]] = {}   # (제공자:모델)별 (시각, 추정 토큰)
_LOCK = threading.Lock()


class LLMError(RuntimeError):
    pass


def log(msg: str) -> None:
    print(msg, file=sys.stderr, flush=True)


def estimate_tokens(text: str) -> int:
    """한국어·영문 혼합 프롬프트의 토큰 수를 보수적으로 어림한다(실측 보정 2.3자/토큰)."""
    return max(1, int(len(text) / 2.3) + 120)


def _short(text: str, n: int = 200) -> str:
    """로그에 남길 한 줄 미리보기(줄바꿈·연속 공백을 하나로)."""
    t = re.sub(r"\s+", " ", (text or "").strip())
    return t[:n] + ("…" if len(t) > n else "")


# JSON 강제(response_format)를 쓸 수 없을 때 프롬프트 끝에 붙이는 지시.
# 강제만 풀고 그냥 다시 보내면 모델이 산문을 써 버려 파싱이 실패한다(2026-12-10 실측).
JSON_ONLY_SUFFIX = ("\n\n[출력 형식 — 반드시 지킨다] 설명·인사·머리말·코드펜스 없이 JSON 객체 하나만 출력한다. "
                    "문자열 안의 줄바꿈은 \\n 으로, 큰따옴표는 \\\" 로 이스케이프한다.")


def _dedupe(items: list[str]) -> list[str]:
    out: list[str] = []
    for m in items:
        m = (m or "").strip()
        if m and m not in out:
            out.append(m)
    return out


def _providers(purpose: str, model_chain: list[str] | None) -> list[dict]:
    """시도 순서대로 제공자 목록을 만든다. Groq → OpenRouter → Gemini → 키 없는 Pollinations."""
    provs: list[dict] = []
    groq_key = os.environ.get("GROQ_API_KEY", "").strip()
    if groq_key:
        chain = _dedupe([os.environ.get("GROQ_MODEL", ""), *(model_chain or MODEL_CHAINS.get(purpose, MODEL_CHAINS["default"]))])
        provs.append({"name": "groq", "base": GROQ_BASE, "key": groq_key, "models": chain, "tpm": TPM})
    or_key = os.environ.get("OPENROUTER_API_KEY", "").strip()
    if or_key:
        models = _dedupe([
            *(os.environ.get("OPENROUTER_MODEL", "") or OPENROUTER_MODEL_DEFAULT).split(","),
            *os.environ.get("OPENROUTER_FALLBACK_MODELS", "").split(","),
        ])
        provs.append({"name": "openrouter", "base": OPENROUTER_BASE, "key": or_key,
                      "models": models, "tpm": OPENROUTER_TPM})
    gem_key = os.environ.get("GEMINI_API_KEY", "").strip()
    if gem_key and os.environ.get("LLM_DISABLE_GEMINI", "").strip() not in ("1", "true"):
        models = _dedupe([
            *(os.environ.get("GEMINI_MODEL", "") or GEMINI_MODEL_DEFAULT).split(","),
            *os.environ.get("GEMINI_FALLBACK_MODELS", "").split(","),
        ])
        provs.append({"name": "gemini", "base": GEMINI_BASE, "key": gem_key,
                      "models": models, "tpm": OPENROUTER_TPM})
    # 마지막 사다리 — API 키가 필요 없다. 이것 때문에 "무료 엔진 한도 소진"으로
    # 발행이 통째로 멈추는 일(2026-12-10·11)이 없어진다.
    if os.environ.get("POLLINATIONS_DISABLE", "").strip() not in ("1", "true"):
        models = _dedupe([
            *(os.environ.get("POLLINATIONS_MODEL", "") or POLLINATIONS_MODEL_DEFAULT).split(","),
            *os.environ.get("POLLINATIONS_FALLBACK_MODELS", "").split(","),
        ])
        provs.append({"name": "pollinations", "base": POLLINATIONS_BASE, "key": "",
                      "models": models, "tpm": 10 ** 9, "path": "/openai"})
    return provs


def _wait_window(window_key: str, need: int, tpm: float, budget_sec: float = 150.0) -> None:
    """분당 토큰 창에 이번 호출 몫을 넣을 수 있을 때까지 기다린다(Groq 무료 8,000 TPM).

    한 호출이 창 하나를 통째로 넘으면 아무리 기다려도 못 넣으므로 그때만 실패로 올린다.
    """
    if need > tpm - TPM_MARGIN:
        raise LLMError(f"한 호출 {need:,}토큰이 분당 한도 {tpm:,.0f}를 넘습니다 — 출력을 줄이세요")
    deadline = time.time() + budget_sec
    while True:
        with _LOCK:
            now = time.time()
            win = [t for t in _WINDOW.get(window_key, []) if now - t[0] < 60]
            _WINDOW[window_key] = win
            used = sum(t[1] for t in win)
            if used + need <= tpm - TPM_MARGIN or not win:
                _WINDOW[window_key].append((now, need))
                return
            oldest = min(t[0] for t in win)
            sleep_for = max(1.0, 61 - (now - oldest))
        if time.time() + sleep_for > deadline:
            raise LLMError(f"{window_key} 분당 토큰 창이 {budget_sec:.0f}초 안에 비지 않았습니다(사용 {used:,}/{tpm:,.0f})")
        log(f"    · {window_key} 분당 토큰 창 대기 {sleep_for:.0f}초 (사용 {used:,} / 한도 {tpm:,.0f})")
        time.sleep(sleep_for)


def _call_model(provider: dict, model: str, prompt: str, *, max_output_tokens: int,
                json_mode: bool, temperature: float, timeout: int, errors: list[str]) -> tuple[str, str] | None:
    """제공자 하나의 모델 하나를 시도한다. 성공하면 (본문, 모델), 포기하면 None."""
    if provider["name"] == "gemini":
        return _call_gemini(provider, model, prompt, max_output_tokens=max_output_tokens,
                            json_mode=json_mode, temperature=temperature, timeout=timeout, errors=errors)
    name, base, api_key, tpm = provider["name"], provider["base"], provider["key"], provider["tpm"]
    url = f"{base}{provider.get('path') or '/chat/completions'}"
    window_key = f"{name}:{model}"
    content = prompt          # 재시도 때 JSON 지시를 덧붙이므로 사본으로 들고 있는다
    strict_tries = 0          # JSON 강제가 400(json_validate_failed)으로 막힌 횟수
    json_retry_done = False   # 강제 없이 JSON 전용 지시로 다시 보낸 적이 있는지
    est_in = estimate_tokens(prompt)
    cap = min(int(max_output_tokens), MAX_OUT, int(tpm - TPM_MARGIN - est_in))
    if cap < 400 and tpm < 1e6:      # 분당 한도가 실제로 빠듯한 제공자(Groq)에만 해당
        errors.append(f"{window_key} 건너뜀: 프롬프트 {est_in:,}토큰으로 분당 한도에 출력 여유 없음")
        return None
    body = {
        "model": model,
        "messages": [{"role": "user", "content": content}],
        "temperature": temperature,
        "max_tokens": cap,
    }
    if json_mode:
        body["response_format"] = {"type": "json_object"}
    if name == "groq" and model.startswith("openai/gpt-oss"):
        body["reasoning_effort"] = os.environ.get("GROQ_REASONING_EFFORT", "low")

    headers = {"Content-Type": "application/json", "User-Agent": UA}
    if api_key:                       # Pollinations 익명 등급은 키가 없다
        headers["Authorization"] = f"Bearer {api_key}"
    if name == "openrouter":
        # OpenRouter 권장 헤더(앱 식별용). 없어도 동작하지만 대시보드 집계와 레이트리밋에 도움이 된다.
        headers["HTTP-Referer"] = "https://insightbriefnews.com"
        headers["X-Title"] = "pickle-automation"
    if name == "pollinations":
        # 익명 대역은 리퍼러로 앱을 구분한다(없어도 동작).
        headers["Referer"] = "https://insightbriefnews.com"

    for attempt in range(6):
        try:
            _wait_window(window_key, est_in + cap, tpm)
            req = urllib.request.Request(
                url,
                data=json.dumps(body, ensure_ascii=False).encode("utf-8"),
                headers=headers,
            )
            with urllib.request.urlopen(req, timeout=timeout) as r:
                data = json.loads(r.read().decode("utf-8"))
            choice = (data.get("choices") or [{}])[0] or {}
            text = ((choice.get("message") or {}).get("content")) or ""
            finish = str(choice.get("finish_reason") or "")
            if not text.strip():
                raise LLMError("빈 응답")
            usage = data.get("usage") or {}
            tail = "" if finish in ("", "stop") else f" · 종료사유 {finish}"
            log(f"    · {window_key} OK — 입력 {usage.get('prompt_tokens', est_in)} / "
                f"출력 {usage.get('completion_tokens', '?')} 토큰{tail}")
            if json_mode:
                # 본문이 JSON 이 아니면 여기서 잡는다. 예전에는 그대로 돌려줘서 호출부가
                # '초안 JSON 파싱 실패: JSON 없음'으로 죽었다(2026-12-10 run 48431766707).
                try:
                    extract_json(text)
                except Exception as exc:  # noqa: BLE001
                    head = _short(text, 200)
                    errors.append(f"{window_key} JSON 아님(종료 {finish or '?'} · {exc}) — 머리: {head}")
                    if finish == "length":
                        log(f"    · {window_key} 출력이 max_tokens({cap})에서 잘려 JSON 이 incomplete — 다음 모델로")
                        return None
                    if "response_format" in body:
                        body.pop("response_format", None)
                        content = prompt + JSON_ONLY_SUFFIX
                        body["messages"] = [{"role": "user", "content": content}]
                        log(f"    · {window_key} JSON 강제 모드인데 응답이 JSON 이 아님 — 강제를 풀고 JSON 전용 지시로 다시")
                        if attempt < 5:
                            continue
                        return None
                    if not json_retry_done:
                        json_retry_done = True
                        content = prompt + JSON_ONLY_SUFFIX
                        body["messages"] = [{"role": "user", "content": content}]
                        log(f"    · {window_key} 응답이 JSON 이 아님(머리: {_short(text, 90)}) — JSON 전용 지시를 붙여 1회 재시도")
                        if attempt < 5:
                            continue
                        return None
                    log(f"    · {window_key} JSON 재시도도 실패 — 다음 모델로 (머리: {_short(text, 90)})")
                    return None
            return text, model
        except urllib.error.HTTPError as exc:
            code = exc.code
            detail = ""
            try:
                detail = exc.read().decode("utf-8", "replace")[:300]
            except Exception:  # noqa: BLE001
                pass
            errors.append(f"{window_key} HTTP {code}: {detail}")
            if code in (400, 404):          # 이 모델 못 씀 → 다음 모델
                if code == 400 and "json_validate_failed" in detail and "response_format" in body:
                    # JSON 강제 모드가 문법 제약으로 문장을 잘라 버리는 모델(qwen 등)이 있다.
                    # 강제를 바로 풀면 다음 응답이 그냥 산문이 되어 파싱이 실패하므로, 먼저
                    # 강제를 유지한 채 온도를 낮춰 한 번 더 시도하고, 그래도 안 되면 푼다.
                    strict_tries += 1
                    if strict_tries == 1 and attempt < 5:
                        body["temperature"] = min(float(body.get("temperature", 0.8)), 0.3)
                        log(f"    · {window_key} JSON 강제 실패(json_validate_failed) — 강제 유지·온도 낮춰 재시도")
                        continue
                    body.pop("response_format", None)
                    content = prompt + JSON_ONLY_SUFFIX
                    body["messages"] = [{"role": "user", "content": content}]
                    errors.append(f"{window_key} JSON 강제 실패 — 강제 없이 재시도")
                    log(f"    · {window_key} JSON 강제가 계속 실패 — 강제 없이 JSON 전용 지시로 재시도")
                    if attempt < 5:
                        continue
                    return None
                break
            if code in (401, 402, 403):     # 키·결제 문제 → 이 제공자 전체를 포기하고 다음 제공자로
                if name == "pollinations" and code == 402:
                    # 익명 등급은 IP당 45초에 1회다. 두 번까지만 기다린다(한 호출이 2분을 넘기지 않게).
                    errors.append(f"{window_key} 무료 등급 대기(45초) 요청 제한")
                    if attempt >= 2:
                        break
                    log(f"    · {window_key} 무료 등급 요청 제한(IP당 45초 1회) — 45초 대기")
                    time.sleep(45)
                    continue
                errors.append(f"{window_key} 인증·결제 문제({code}) — {name} 건너뜀")
                raise _ProviderDead()
            if code in (502, 503) and name == "pollinations":
                # 'Classic API at its limit' — 잠시 뒤 풀린다(2026-12-11 실측). 세 번까지만 재시도.
                errors.append(f"{window_key} 일시 용량 초과({code})")
                if attempt >= 2:
                    break
                log(f"    · {window_key} 무료 엔진 혼잡({code}) — 12초 뒤 재시도")
                time.sleep(12)
                continue
            if code == 429:                 # 분당/하루 한도
                m = (re.search(r"retry[- ]after[\"']?\s*[:=]\s*\"?(\d+)", detail, re.I)
                     or re.search(r"try again in\s*(\d+(?:\.\d+)?)\s*s", detail, re.I))
                if m:
                    retry = min(150, int(float(m.group(1))) + 5)
                elif "output tokens per minute" in detail or "OTPM" in detail:
                    retry = 65               # 출력 토큰 한도는 분당 창이 비어야 풀린다
                else:
                    retry = min(90, 20 * (attempt + 1))
                low = detail.lower()
                if "per day" in low or "tpd" in low or "free-models-per-day" in low or "daily" in low:
                    break                    # 하루 한도 소진 → 다음 모델/제공자
                # OTPM·TPM 은 분당 창이라 빨리 다시 던져도 같은 답이 온다(2026-11-30 실측: 20·40·60초 모두 실패, 65초 이상이면 통과).
                if "per minute" in low or "otpm" in low:
                    retry = max(retry, 65)
                if attempt >= 5:
                    break
                log(f"    · {window_key} 분당 한도 — {retry}초 대기")
                time.sleep(retry)
                continue
            if code in (500, 502, 503, 504):
                if attempt >= 1:
                    break
                time.sleep(10 * (attempt + 1))
                continue
            break
        except _ProviderDead:
            raise
        except Exception as exc:  # noqa: BLE001
            errors.append(f"{window_key} {type(exc).__name__}: {exc}")
            time.sleep(5 * (attempt + 1))
    return None


class _ProviderDead(Exception):
    """키·결제 문제로 이 제공자를 더 쓸 수 없음."""


def _call_gemini(provider: dict, model: str, prompt: str, *, max_output_tokens: int,
                 json_mode: bool, temperature: float, timeout: int,
                 errors: list[str]) -> tuple[str, str] | None:
    """Gemini 무료 등급 호출(OpenAI 형식이 아니라 별도 처리). 키는 쿼리로 붙인다."""
    window_key = f"gemini:{model}"
    url = f"{provider['base']}/models/{model}:generateContent?key={provider['key']}"
    cfg: dict = {"temperature": temperature, "maxOutputTokens": int(min(max_output_tokens, MAX_OUT))}
    if json_mode:
        cfg["responseMimeType"] = "application/json"
    content = prompt
    for attempt in range(3):
        body = {"contents": [{"role": "user", "parts": [{"text": content}]}], "generationConfig": cfg}
        try:
            req = urllib.request.Request(url, data=json.dumps(body, ensure_ascii=False).encode("utf-8"),
                                         headers={"Content-Type": "application/json", "User-Agent": UA})
            with urllib.request.urlopen(req, timeout=timeout) as r:
                data = json.loads(r.read().decode("utf-8"))
            cand = (data.get("candidates") or [{}])[0] or {}
            parts = ((cand.get("content") or {}).get("parts")) or []
            text = "".join(str(p.get("text") or "") for p in parts if isinstance(p, dict))
            finish = str(cand.get("finishReason") or "")
            if not text.strip():
                errors.append(f"{window_key} 빈 응답(종료 {finish or '?'})")
                return None
            log(f"    · {window_key} OK — 출력 {len(text)}자")
            if json_mode:
                try:
                    extract_json(text)
                except Exception as exc:  # noqa: BLE001
                    errors.append(f"{window_key} JSON 아님({exc})")
                    if finish == "MAX_TOKENS" or not json_mode:
                        return None
                    content = prompt + JSON_ONLY_SUFFIX   # JSON 전용 지시를 붙여 1회 재시도
                    if attempt < 2:
                        continue
                    return None
            return text, model
        except urllib.error.HTTPError as exc:
            detail = ""
            try:
                detail = exc.read().decode("utf-8", "replace")[:300]
            except Exception:  # noqa: BLE001
                pass
            errors.append(f"{window_key} HTTP {exc.code}: {detail}")
            if exc.code in (401, 403, 404):
                raise _ProviderDead()
            low = detail.lower()
            if exc.code == 429 or "quota" in low or "rate" in low:
                if "per day" in low or "daily" in low or "quota" in low:
                    return None
                time.sleep(min(30, 10 * (attempt + 1)))
                continue
            if exc.code >= 500:
                time.sleep(5 * (attempt + 1))
                continue
            return None
        except Exception as exc:  # noqa: BLE001
            errors.append(f"{window_key} {type(exc).__name__}: {exc}")
            time.sleep(3 * (attempt + 1))
    return None


def call_llm(prompt: str, *, max_output_tokens: int = 3000, json_mode: bool = False,
             temperature: float = 0.9, purpose: str = "default",
             model_chain: list[str] | None = None, timeout: int = 240) -> tuple[str, str]:
    """프롬프트 하나를 보내고 (본문, 쓴 모델) 을 돌려준다. 실패하면 LLMError.

    Groq 모델 사슬을 먼저 쓰고, 전부 실패하면 OpenRouter 무료 모델로 넘어간다.
    """
    providers = _providers(purpose, model_chain)
    if not providers:
        raise LLMError("쓸 수 있는 무료 엔진이 없습니다(키 없는 폴백까지 꺼져 있음). POLLINATIONS_DISABLE·시크릿을 확인하세요.")

    errors: list[str] = []
    for provider in providers:
        for model in provider["models"]:
            try:
                got = _call_model(provider, model, prompt, max_output_tokens=max_output_tokens,
                                  json_mode=json_mode, temperature=temperature,
                                  timeout=timeout, errors=errors)
            except _ProviderDead:
                break
            if got:
                return got
        untried = [p["name"] for p in providers[providers.index(provider) + 1:]]
        if untried:
            log(f"    · {provider['name']} 사슬 실패 — 다음 무료 엔진({', '.join(untried)})으로 폴백합니다")
    raise LLMError("모든 모델 시도 실패: " + " | ".join(errors[-4:]))


_FENCE_RE = re.compile(r"```[ \t]*(?:json|JSON)?[ \t]*\r?\n?(.*?)(?:```|\Z)", re.S)


def _scan_json_objects(text: str) -> list[dict]:
    """본문에서 디코딩되는 JSON 객체를 모두 모은다.

    strict=False 라서 문자열 안에 그대로 들어온 줄바꿈·탭(제어문자)도 받아들인다.
    모델이 body_markdown 안의 개행을 이스케이프하지 않아 파싱이 통째로 실패하던
    경우를 여기서 흡수한다.
    """
    dec = json.JSONDecoder(strict=False)
    found: list[dict] = []
    i = 0
    while True:
        i = text.find("{", i)
        if i < 0:
            break
        try:
            obj, end = dec.raw_decode(text, i)
        except json.JSONDecodeError:
            i += 1
            continue
        if isinstance(obj, dict) and obj:
            found.append(obj)
        i = max(end, i + 1)
    return found


def _repair_json_text(text: str) -> str:
    """모델이 흔히 내는 문법 오류를 고친다(주석·쉼표 뒤 닫는 괄호·파이썬 리터럴)."""
    t = re.sub(r"/\*.*?\*/", "", text, flags=re.S)
    t = re.sub(r"(?m)^\s*//.*$", "", t)
    t = re.sub(r",\s*([}\]])", r"\1", t)
    t = re.sub(r"\bTrue\b", "true", t)
    t = re.sub(r"\bFalse\b", "false", t)
    t = re.sub(r"\bNone\b", "null", t)
    return t


def _pick_largest(found: list[dict]) -> dict:
    return max(found, key=lambda o: sum(len(str(v)) for v in o.values()))


def extract_json(text: str) -> dict:
    """모델이 JSON 앞뒤에 말을 붙이거나 코드펜스로 감싸도 가장 큰 객체를 건져낸다."""
    if not (text or "").strip():
        raise LLMError("응답이 비어 있습니다")
    raw = text.strip()
    blocks = [m.group(1).strip() for m in _FENCE_RE.finditer(raw)]
    for cand in [*blocks, raw]:
        found = _scan_json_objects(cand)
        if found:
            return _pick_largest(found)
    found = _scan_json_objects(_repair_json_text(raw))
    if found:
        return _pick_largest(found)
    raise LLMError(f"응답에서 JSON 객체를 찾지 못했습니다 — 머리: {_short(raw, 160)}")


def strip_html(text: str) -> str:
    return re.sub(r"<[^>]+>", "", text)
