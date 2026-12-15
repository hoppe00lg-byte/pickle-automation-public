#!/usr/bin/env python3
"""네이버 웹소설 다음 회차 원고를 GitHub Actions에서 미리 만든다 (Groq 무료, 0원)

피클 예약 작업(`📖-네이버-웹소설-매일-연재-업로드`)이 회차마다 5,000자 원고를 직접
쓰면 매번 비싼 모델 토큰을 쓴다. 이 스크립트가 전날 밤/당일 아침에 다음 회차 원고를
`webnovel/{novelId}/ep{NNN}.md` 로 만들어 두고, 피클은 그 파일을 읽어 **업로드만** 한다.

원고는 한 번에 쓰지 않는다. 무료 한도가 모델별 8,000 TPM 이라 5,000자를 한 호출로
받을 수 없어서, ① 3장면 설계(JSON) → ② 장면별 집필 3회 → ③ 요약·다음화 설계(JSON)
순서로 나눠 호출한다(장면마다 앞 장면의 마지막 문단을 이어받는다).

상태 파일 `webnovel/{novelId}/state.json`
  title, genre, logline, style, characters{}, recent[{ep,title,summary}], last_episode,
  next{ep,title,plan}, length{min,max}, author_note, rules[]

환경변수
  GROQ_API_KEY        (선택*) Groq 무료 키 — 1순위
  GROQ_MODEL          (선택) 첫 모델
  OPENROUTER_API_KEY  (선택*) Groq 한도 소진 시 폴백(0원)
  OPENROUTER_MODEL    (선택) 기본 meta/muse-ember-1.1:free
  (*) 둘 중 하나는 있어야 합니다 — llm_client 가 순서대로 시도합니다.
사용법
  python3 scripts/generate_webnovel_drafts.py --list
  python3 scripts/generate_webnovel_drafts.py --novel 1253775
  python3 scripts/generate_webnovel_drafts.py --all --dry-run
  python3 scripts/generate_webnovel_drafts.py --novel 1253775 --ep 10 --force
"""
from __future__ import annotations

import base64
import argparse
import json
import os
import re
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from llm_client import LLMError, call_llm, extract_json, log  # noqa: E402

KST = timezone(timedelta(hours=9))
ROOT = Path(__file__).resolve().parents[1]
BASE = ROOT / "webnovel"

# 공개 콘텐츠에 나오면 안 되는 실제 신상·회사·거주지 (사용자 지시)
DENYLIST = [
    # 공개 저장소 노출 방지: 신상·연락처 금지 문자열은 평문 대신 base64로만 두고 여기서 디코드합니다.
    base64.b64decode(_s).decode("utf-8") for _s in (
        "7JyI7Iqk66mU7J2065Oc", "67mE7Jeg7J247YSw64K07IWU64Kg", "67mE7Jeg7J247YSw64K07IWU64SQ", "7J207KKF6re8",
        "7J207IiY7ZiE", "7J207KeA7Jyk", "67Cx7ISd64+Z", "7J287IKw64+Z6rWs",
        "aG9wcGUwMA==", "ODI4OC04NjU4", "ODI4ODg2NTg=", "6rCc7J247ZqM7IOd",
        "7Iuk7JeF6riJ7Jes",
    )
]
BANNED_PHRASES = [
    "지금부터", "알아보겠습니다", "여러분", "그러던 어느 날", "결론적으로",
    "이야기는 여기서 끝이 아니다", "과연", "어떻게 되었을까요",
]


def kst_now() -> datetime:
    return datetime.now(KST)


def load_state(novel: str) -> dict:
    p = BASE / novel / "state.json"
    if not p.exists():
        raise SystemExit(f"상태 파일이 없습니다: {p}")
    return json.loads(p.read_text(encoding="utf-8"))


def save_state(novel: str, state: dict) -> None:
    p = BASE / novel / "state.json"
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(state, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def body_chars(text: str) -> tuple[int, int]:
    return len(text), len(re.sub(r"\s+", "", text))


def state_digest(state: dict, max_recent: int = 3) -> str:
    """프롬프트에 넣을 압축 상태(인물·최근 줄거리·규칙)."""
    chars = "\n".join(f"- {k}: {v}" for k, v in (state.get("characters") or {}).items())
    recent = ""
    for r in (state.get("recent") or [])[-max_recent:]:
        recent += f"- {r['ep']}화 「{r.get('title','')}」 {r.get('summary','')}\n"
    rules = "\n".join(f"- {r}" for r in (state.get("rules") or []))
    return (
        f"[작품] {state['title']} (장르 {state.get('genre','')})\n"
        f"[로그라인] {state.get('logline','')}\n"
        f"[문체·연출] {state.get('style','')}\n"
        f"[인물]\n{chars}\n"
        f"[최근 줄거리]\n{recent}"
        f"[지켜야 할 규칙]\n{rules}\n"
    )


OUTLINE_PROMPT = """한국 네이버 웹소설 챌린지리그 연재 원고를 준비한다. 아래 작품 상태와 이번 화 계획을 읽고,
이번 화를 **장면 3개**로 나눠 설계만 하라. 본문은 쓰지 않는다.

{state}
[이번 화] {ep}화 「{title}」
[이번 화 계획] {plan}

지침
- 1장면은 {scene_lo}~{scene_hi}자 분량에 해당한다. 세 장면을 합쳐 공백 포함 {total_lo}~{total_hi}자가 되게 설계한다.
- 각 장면에 ① 무슨 일이 일어나는지 2문장 ② 등장인물과 그들이 원하는 것 ③ 이 장면이 끝날 때 남기는 긴장·의문 ④ 실제로 넣을 구체적 사실(서류명·금액·시각·장소·숫자) 2개 이상을 적는다.
- 3장면의 마지막은 다음 화가 궁금해지는 절단으로 끝난다. 계획에 적힌 절단 요소를 반드시 살린다.
- 앞 화에서 확정된 사실과 어긋나면 안 된다. 새로운 인물은 꼭 필요할 때만 1명까지.
- 대사와 행동으로 보여줄 수 있는 것은 설명하지 않는다.

출력은 JSON 하나만.
{{"scenes":[{{"no":1,"beats":"...","goal":"...","tension":"...","facts":["...","..."]}}, ...],
 "ended_facts":["이번 화에서 확정되는 사실 3개"]}}"""

WRITE_PROMPT = """한국 네이버 웹소설 본문을 집필한다. 아래 상태·설계를 지켜 **{no}장면만** 쓴다.

{state}
[이번 화] {ep}화 「{title}」
[전체 설계]
{outline}

[이번 장면({no}/3) 설계] {beats}
- 목표: {goal}
- 남길 긴장: {tension}
- 넣을 구체적 사실: {facts}

{prior}
[쓰기 규칙]
- 분량: 공백 포함 **{scene_lo}~{scene_hi}자**. 이 장면 하나만 쓴다. 짧게 끝내면 안 되고, 대사·행동·감각 묘사를 촘촘히 넣어 {scene_lo}자 아래로 내려가지 않는다.
- 3인칭 제한시점(주인공의 눈과 감각). 문장은 짧게 끊고, 감정은 행동·감각으로 보여준다.
- 대사는 실제 사람이 말하듯. 설명조·요약조 금지. 장면 전환은 한 줄 띄우기로.
- "지금부터", "여러분", "과연", "알아보겠습니다" 같은 상투적 표현 금지. 소제목·번호 매기기 금지.
- 설계에 적힌 구체적 사실(서류명·금액·시각·숫자)을 본문에 자연스럽게 녹인다. 없는 사실을 새로 만들지 않는다.
- 본문만 출력한다(머리말·설명·따옴표 감싸기 금지)."""

FILL_PROMPT = """아래는 웹소설 {ep}화 본문이다. 분량이 부족하다({cur}자 / 목표 {target}자).
**앞부분을 고치지 말고**, 마지막 장면 흐름에 자연스럽게 이어지는 문단을 {need}자 정도 덧붙여라.
설계의 절단 요소로 끝나야 한다. 본문만 출력한다.

[본문 마지막 부분]
{tail}

[이번 화 설계 마지막 장면] {beats}"""

SUMMARY_PROMPT = """아래는 네이버 웹소설 {ep}화 본문이다. 다음 화를 이어 쓰는 사람이 읽을 기록을 남긴다.
JSON 하나만 출력하라. 본문에 없는 내용을 만들지 말 것.

{state}
[이번 화 본문]
{body}

{{"summary":"이번 화에서 확정된 사건·인물 관계·복선 6~8줄(각 줄은 사실 위주, 80자 이내)",
 "next_title":"다음 화 제목(12자 이내, 따옴표 없이)",
 "next_plan":"다음 화에서 다뤄야 할 것 3~4개(절단 회수·새 긴장·구체적 사실 후보)",
 "author_note":"작가의 말 2줄(독자에게 하는 말, 이번 화 감상 유도)"}}"""


def slug_title(title: str) -> str:
    return re.sub(r"\s+", " ", title).strip()


def compose_outline(state: dict, ep: int, title: str, plan: str) -> dict:
    lo, hi = (state.get("length") or {}).get("min", 4500), (state.get("length") or {}).get("max", 5500)
    scene_lo, scene_hi = max(700, (lo + 150) // 3), (hi + 150) // 3
    prompt = OUTLINE_PROMPT.format(state=state_digest(state), ep=ep, title=title, plan=plan,
                                   scene_lo=scene_lo, scene_hi=scene_hi,
                                   total_lo=lo + 150, total_hi=hi - 100)
    text, model = call_llm(prompt, max_output_tokens=2000, json_mode=True,
                           temperature=0.85, purpose="webnovel")
    data = extract_json(text)
    scenes = data.get("scenes") or []
    if len(scenes) < 3:
        raise LLMError(f"장면 설계가 3개 미만입니다({len(scenes)}개)")
    return {"scenes": scenes[:3], "ended_facts": data.get("ended_facts") or [], "model": model}


def write_scene(state: dict, ep: int, title: str, outline: dict, idx: int, prev_text: str) -> tuple[str, str]:
    sc = outline["scenes"][idx]
    prior = ""
    if prev_text:
        prior = "[앞 장면 마지막 부분 — 그대로 이어서 쓴다]\n" + prev_text[-900:] + "\n"
    prompt = WRITE_PROMPT.format(
        state=state_digest(state), ep=ep, title=title,
        outline="\n".join(f"  {s['no']}) {s.get('beats','')}" for s in outline["scenes"]),
        no=idx + 1, beats=sc.get("beats", ""), goal=sc.get("goal", ""),
        tension=sc.get("tension", ""), facts=", ".join(sc.get("facts") or []),
        prior=prior,
        scene_lo=max(700, ((state.get("length") or {}).get("min", 4500) + 150) // 3),
        scene_hi=((state.get("length") or {}).get("max", 5500) + 150) // 3,
    )
    text, model = call_llm(prompt, max_output_tokens=4000, json_mode=False,
                           temperature=0.95, purpose="webnovel")
    return clean_body(text), model


def clean_body(text: str) -> str:
    t = text.strip()
    t = re.sub(r"^```[a-z]*\s*", "", t)
    t = re.sub(r"\s*```$", "", t)
    t = re.sub(r"^\s*(?:\[?\d+장면\]?|장면\s*\d+)\s*[:.\-]?\s*", "", t, flags=re.M)
    t = re.sub(r"\n{3,}", "\n\n", t)
    return t.strip()


def check_body(body: str, state: dict) -> list[str]:
    problems = []
    lo, hi = (state.get("length") or {}).get("min", 4500), (state.get("length") or {}).get("max", 5500)
    with_sp, no_sp = body_chars(body)
    if with_sp < lo:
        problems.append(f"분량 부족 {with_sp}자 < {lo}자")
    if with_sp > hi + 600:
        problems.append(f"분량 초과 {with_sp}자 > {hi + 600}자")
    for w in DENYLIST:
        if w in body:
            problems.append(f"금지어 '{w}'")
    hanja = re.findall(r"[\u4e00-\u9fff]+", body)
    if hanja:
        problems.append("한자·중국어 섞임: " + ", ".join(hanja[:5]))
    hits = [p for p in BANNED_PHRASES if p in body]
    if hits:
        problems.append("상투적 표현: " + ", ".join(hits))
    return problems


def generate(novel: str, ep: int | None = None, force: bool = False, dry_run: bool = False) -> dict:
    state = load_state(novel)
    last = int(state.get("last_episode") or 0)
    nxt = state.get("next") or {}
    ep = ep or int(nxt.get("ep") or last + 1)
    title = slug_title(nxt.get("title") or f"{ep}화")
    plan = nxt.get("plan") or ""
    out = BASE / novel / f"ep{ep:03d}.md"
    if out.exists() and not force:
        log(f"[{novel}] {ep}화 원고가 이미 있습니다 — 건너뜀 ({out.name})")
        return {"novel": novel, "ep": ep, "skipped": True, "path": str(out)}

    models: list[str] = []
    t0 = time.time()
    log(f"[{novel}] {ep}화 「{title}」 설계 중…")
    outline = compose_outline(state, ep, title, plan)
    models.append(outline["model"])

    parts: list[str] = []
    for i in range(3):
        log(f"[{novel}] {ep}화 {i + 1}/3 장면 집필 중… ({body_chars(chr(10).join(parts))[0]}자)")
        text, model = write_scene(state, ep, title, outline, i, "\n\n".join(parts))
        parts.append(text)
        models.append(model)
    body = "\n\n".join(p for p in parts if p.strip())

    problems = check_body(body, state)
    lo = (state.get("length") or {}).get("min", 4500)
    for fill_no in range(2):
        with_sp, _ = body_chars(body)
        if with_sp >= lo:
            break
        need = min(1400, lo + 150 - with_sp)
        log(f"[{novel}] {ep}화 분량 {with_sp}자 — {need}자 보충({fill_no + 1}차)")
        sc = outline["scenes"][-1]
        text, model = call_llm(
            FILL_PROMPT.format(ep=ep, cur=with_sp, target=lo + 150, need=need,
                               tail=body[-900:], beats=sc.get("beats", "")),
            max_output_tokens=min(1200, int(need * 0.9) + 200), json_mode=False,
            temperature=0.9, purpose="webnovel")
        body = body.rstrip() + "\n\n" + clean_body(text)
        models.append(model)
        problems = check_body(body, state)

    if problems:
        log(f"[{novel}] {ep}화 점검 경고: " + " / ".join(problems))

    # 요약·다음 화 설계
    summary_model = ""
    try:
        text, summary_model = call_llm(
            SUMMARY_PROMPT.format(state=state_digest(state, 2), body=body[-6000:], ep=ep),
            max_output_tokens=1200, json_mode=True, temperature=0.6, purpose="webnovel")
        meta = extract_json(text)
        models.append(summary_model)
    except LLMError as exc:
        log(f"[{novel}] {ep}화 요약 실패({exc}) — 상태 파일은 요약 없이 갱신")
        meta = {"summary": "(요약 없음 — 직접 확인)", "next_title": "", "next_plan": "", "author_note": ""}

    with_sp, no_sp = body_chars(body)
    author_note = (meta.get("author_note") or "").strip()
    note_rule = (state.get("author_note") or "").strip()
    ost = state.get("ost") or {}
    ost_line = ""
    if ost and int(ost.get("episode") or 0) in (0, ep):
        ost_line = f"이번 화와 이어지는 노래 — 세아(SEA) 「{ost.get('title','')}」 {ost.get('youtube','')}\n{ost.get('search','')}"
        if author_note:
            author_note = author_note.rstrip() + "\n\n" + ost_line
        else:
            author_note = ost_line
    doc = [
        "---",
        f"novelId: {novel}",
        f"title: {state['title']}",
        f"episode: {ep}",
        f"episode_title: {title}",
        f"chars_with_space: {with_sp}",
        f"chars_no_space: {no_sp}",
        f"models: {', '.join(dict.fromkeys(models))}",
        f"generated_at: {kst_now().strftime('%Y-%m-%d %H:%M')} KST",
        f"problems: {'; '.join(problems) if problems else 'none'}",
        "---",
        "",
        body.strip(),
    ]
    if author_note or note_rule:
        doc += ["", "---", "", "작가의 말", "", author_note or note_rule]
    doc += ["", "---", "", "## 업로드 담당(피클) 메모", "",
            f"- 본문 {with_sp}자(공백 제외 {no_sp}자) · 위 본문을 그대로 네이버 등록창에 넣는다.",
            "- 새로 창작하지 않는다. 오탈자·설정 충돌처럼 명백한 오류만 고친다.",
            f"- 점검: {'문제 없음' if not problems else ' / '.join(problems)}",
            (f"- 작가의 말 규칙: {note_rule}" if note_rule else "- 작가의 말: 위 내용을 그대로 쓴다."),
            f"- 다음 화 예정: {meta.get('next_title','')} — {meta.get('next_plan','')}"]
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text("\n".join(doc) + "\n", encoding="utf-8")
    log(f"[{novel}] {ep}화 저장: {out} ({with_sp}자, {time.time() - t0:.0f}초)")

    if not dry_run:
        recent = list(state.get("recent") or []) + [{
            "ep": ep, "title": title, "summary": meta.get("summary", "")}]
        state["recent"] = recent[-5:]
        state["last_episode"] = ep
        state["next"] = {
            "ep": ep + 1,
            "title": meta.get("next_title") or "",
            "plan": meta.get("next_plan") or "",
        }
        save_state(novel, state)

    return {"novel": novel, "ep": ep, "chars": with_sp, "problems": problems,
            "path": str(out.relative_to(ROOT)), "models": list(dict.fromkeys(models)),
            "title": title, "seconds": round(time.time() - t0)}


def main() -> int:
    ap = argparse.ArgumentParser(description="웹소설 다음 회차 원고 사전 생성(Groq 무료)")
    ap.add_argument("--novel", action="append", help="novelId (여러 번 지정 가능)")
    ap.add_argument("--all", action="store_true", help="webnovel/*/state.json 전부")
    ap.add_argument("--ep", type=int, help="회차 번호 지정(기본: state.last_episode+1)")
    ap.add_argument("--force", action="store_true", help="이미 있어도 다시 쓴다")
    ap.add_argument("--dry-run", action="store_true", help="상태 파일을 갱신하지 않는다")
    ap.add_argument("--list", action="store_true", help="연재 목록만 출력")
    args = ap.parse_args()

    if args.list or not (args.novel or args.all):
        for p in sorted(BASE.glob("*/state.json")):
            s = json.loads(p.read_text(encoding="utf-8"))
            n = s.get("next") or {}
            print(f"{p.parent.name}  {s.get('last_episode')}화까지 · 다음 {n.get('ep')}화 "
                  f"「{n.get('title','')}」 {s['title']}")
        return 0

    novels = args.novel or [p.parent.name for p in sorted(BASE.glob("*/state.json"))]
    results, failed = [], 0
    for n in novels:
        try:
            results.append(generate(n, ep=args.ep, force=args.force, dry_run=args.dry_run))
        except Exception as exc:  # noqa: BLE001
            failed += 1
            print(f"[{n}] 실패: {exc}", file=sys.stderr)
            results.append({"novel": n, "error": str(exc)[:300]})
    (BASE / "run-meta.json").write_text(json.dumps({
        "generated_at": kst_now().strftime("%Y-%m-%d %H:%M:%S"),
        "results": results, "failed": failed,
    }, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(results, ensure_ascii=False, indent=1))
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
