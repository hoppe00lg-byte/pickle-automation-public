#!/usr/bin/env python3
"""유튜브 쇼츠·롱폼 초안 자동 생성 (Gemini REST API, 표준 라이브러리만 사용)

트렌드 레이더(`trend-radar/output/radar-youtube.json`)의 떡상 주제에서
1) 정보 채널 쇼츠 1편(결론 카드 + 45~55초 대본 + 2초 컷 이미지 프롬프트 + ASS 자막)
2) 딥히스토리 롱폼 1편(대본 + 챕터/설명란/태그 5개 + 장면 이미지 프롬프트)
의 **초안**을 `youtube-drafts/{YYYY-MM-DD}/`에 만든다. 업로드는 하지 않는다.
MP4 렌더는 `render_shorts.py`(ffmpeg)가 맡는다.

환경변수
  GEMINI_API_KEY   (필수)
  GEMINI_MODEL     (선택) 첫 시도 모델
  DRAFT_DATE       (선택) YYYY-MM-DD, 기본 오늘(KST)

사용법
  python3 scripts/generate_youtube_drafts.py
  python3 scripts/generate_youtube_drafts.py --only shorts
  python3 scripts/generate_youtube_drafts.py --only longform --date 2026-11-27
  python3 scripts/generate_youtube_drafts.py --no-news      # 뉴스 RSS 없이 레이더만
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import yt_common as Y  # noqa: E402

SHORTS_SCENES = 25
SHORTS_SECONDS_PER_SCENE = 2.0
HOOK_SECONDS = 1.5

CATEGORY_NEWS_QUERIES = {
    "생활정보·지원금·절약": ["지원금 신청", "난방비 지원", "에너지바우처"],
    "은퇴·연금·재테크": ["국민연금 수령", "노후 연금"],
    "건강·시니어": ["노인 건강", "혈당 관리"],
    "역사·미스터리": ["역사 발굴", "문화재"],
}


# ---------------------------------------------------------------- 근거 자료
def build_sources(topic: dict, categories: dict[str, list[dict]], use_news: bool) -> list[dict]:
    pool: list[dict] = [{
        "title": topic.get("title", ""),
        "url": topic.get("url", ""),
        "source": topic.get("channel", "") or "YouTube",
        "published": topic.get("published", ""),
        "note": f"레이더 1순위({topic.get('category','')}) · 조회수 {topic.get('views','?')} · 구독자 {topic.get('subscriber','?')}",
    }]
    for it in Y.radar_items_for(categories, topic.get("category", ""), limit=5):
        if it.get("url") == topic.get("url"):
            continue
        pool.append({
            "title": it.get("title", ""), "url": it.get("url", ""),
            "source": it.get("channel", "") or "YouTube",
            "published": it.get("published", ""),
            "note": "같은 분야 경쟁 영상(제목·구성 참고용, 사실 근거 아님)",
        })
    if use_news:
        tokens = sorted(Y.topic_signature(topic.get("title", "")), key=len, reverse=True)
        queries: list[str] = []
        if tokens:
            queries.append(" ".join(tokens[:3]))
        queries += CATEGORY_NEWS_QUERIES.get(topic.get("category", ""), [])[:2]
        key_tokens = tokens[:2]
        news = []
        for q in queries:
            for h in Y.fetch_google_news(q, limit=5):
                news.append({**h, "note": f"구글 뉴스 RSS({q}, 최근 14일)"})
        # 주제 핵심어가 제목에 있는 기사부터(지자체·기업 단신이 영상의 중심이 되지 않게)
        def relevant(item: dict) -> bool:
            return any(k in item.get("title", "") for k in key_tokens)
        news.sort(key=lambda h: (not relevant(h),))
        for h in news:
            pool.append(h)
    seen, out = set(), []
    for s in pool:
        key = re.sub(r"\s+", "", s.get("title", ""))[:60]
        if not key or key in seen:
            continue
        seen.add(key)
        out.append(s)
    return out[:12]


def format_sources(pool: list[dict]) -> str:
    lines = []
    for i, s in enumerate(pool, 1):
        lines.append(f"[S{i}] ({s.get('published') or '날짜 미상'} · {s.get('source') or '출처 미상'}) "
                     f"{s['title']}\n      {s['url']}\n      메모: {s.get('note','')}")
    return "\n".join(lines)


# ---------------------------------------------------------------- 주제 선택
def choose_topic(candidates: list[dict], prefix: str, log: dict) -> dict:
    """최근 14일과 같은 주제(자카드 0.5 이상)는 건너뛴다. 전부 겹치면 1순위를 각도만 바꿔 쓴다."""
    history = Y.recent_topics(prefix, days=14)
    sigs = [h["signature"] for h in history]
    for idx, it in enumerate(candidates):
        sig = Y.topic_signature(it.get("title", ""))
        worst = max((Y.similarity(sig, h) for h in sigs), default=0.0)
        if worst >= 0.5:
            log.setdefault("skipped_duplicates", []).append(
                {"title": it.get("title", ""), "similarity": round(worst, 2)})
            continue
        if idx > 0:
            log.setdefault("notes", []).append(
                f"1순위 주제가 최근 14일과 겹쳐 {idx + 1}순위로 대체: {it.get('title','')[:60]}")
        return {**it, "pivot": False}
    if not candidates:
        raise RuntimeError("레이더에 쓸 후보 주제가 없습니다.")
    top = candidates[0]
    log.setdefault("warnings", []).append(
        "레이더 후보가 모두 최근 14일 주제와 겹침 — 1순위로 다른 각도에서 쓴다.")
    return {**top, "pivot": True}


# ---------------------------------------------------------------- 쇼츠
SHORTS_SCHEMA = """{"title": "유튜브 제목(숫자 포함, 40자 이내)",
 "hook_card": "0~1.5초 결론 카드(16자 이내)",
 "hook_sub": "보조 한 줄(24자 이내)",
 "scenes": [{"i": 1, "narration": "9~13자 한 문장", "card": "화면 문구 6~14자",
             "image_prompt": "English prompt, 9:16 vertical photo, no text"}],
 "caption": "설명란 3줄",
 "hashtags": ["#태그", "#태그", "#태그", "#태그", "#태그"],
 "cta": "마지막 장면 한 문장",
 "sources": ["S1", "S3"],
 "fact_check": ["근거로 확인한 것", "발행 전 확인할 것"]}"""


def shorts_prompt(topic: dict, sources: list[dict], shorts_ref: list[dict], recent: list[dict],
                  fix_notes: str = "") -> str:
    bench = (f"- 벤치마크: 「{topic.get('title','')}」 {topic.get('channel','')} "
             f"(조회수 {topic.get('views','?')}, 업로드 {topic.get('published','?')})")
    ref = ""
    if shorts_ref:
        ref = "\n[이 분야에서 최근 터진 쇼츠 — 훅 구조만 참고, 문장은 베끼지 말 것]\n" + "\n".join(
            f"- 「{s.get('title','')[:70]}」 조회수 {s.get('views','?')}" for s in shorts_ref[:3])
    recent_txt = "\n".join(f"- {h['date']}: {h['title'][:70]}" for h in recent) or "- 없음"
    pivot = ("\n[주의] 이 주제는 최근에 이미 다뤘다. 같은 소재를 말하더라도 **다른 지원금/다른 각도**로 잡아라.\n"
             if topic.get("pivot") else "")
    fix = f"\n[직전 시도에서 지적된 점 — 반드시 고쳐라]\n{fix_notes}\n" if fix_notes else ""
    return f"""너는 한국 유튜브 '정보' 채널(생활정보·지원금·절약)의 세로 쇼츠 대본 작가다.
아래 [근거 자료]에 적힌 내용만 사실로 인정한다. 근거에 없는 금액·기한·기관명은 절대 만들지 않는다.

[오늘의 주제]
- 분야: {topic.get('category','')}
{bench}{ref}

[최근 14일 이미 다룬 주제 — 같은 각도 반복 금지]
{recent_txt}
{pivot}
[근거 자료]
{format_sources(sources)}

[만들 것 — 45~55초 세로 쇼츠]
1) hook_card: 0~1.5초 화면에 띄우는 **결론** 카드(질문·인사 아님). 예: "난방비 지원금, 신청 안 하면 0원",
   "12월 31일 지나면 못 받습니다". 16자 이내, 마침표 없이. hook_sub: 보조 한 줄(대상·금액·기한 중 가장 센 것, 24자 이내).
2) scenes: 정확히 {SHORTS_SCENES}개, 장면당 2초.
   - narration: **9~14자(공백 제외)** 한 문장. 대부분 11자 안팎. 16자를 넘는 장면은 3개 이하.
     {SHORTS_SCENES}개 합계 **280~350자**(음성으로 읽으면 50~57초). 문장이 길어지면 둘로 쪼개 다음 장면으로 넘겨라.
     해요체, 앞 장면과 같은 말 반복 금지. 숫자는 근거에 있는 것만.
   - card: 화면에 크게 띄울 6~14자 핵심어(숫자·금액·기한·기관명 우선).
   - image_prompt: 영어 1~2문장. 9:16 세로 실사 다큐 사진. 한국의 일상 공간(아파트 보일러실, 주민센터 창구,
     고지서를 든 손, 주방, 관리사무소). 사람 얼굴 클로즈업·글자·로고·워터마크·일러스트 금지.
3) 주제의 뼈대는 **전국 공통 제도·기준**(정부·공공기관 사업, 신청 자격, 금액, 기한)으로 잡는다.
   특정 지자체·기업의 개별 단신(○○시 신청률, △△발전소 연탄 나눔)은 근거에 있어도 영상의 중심으로 삼지 말고,
   꼭 필요하면 예시로 1회만 언급한다. 제목에도 지자체·기업 이름을 쓰지 않는다.
4) 흐름: 1~3 무엇이 바뀌었나 → 4~8 대상·금액(숫자) → 9~15 신청 조건·기한 → 16~21 신청 방법·준비물 →
   22~24 헷갈리는 함정(중복 수급·소급 불가 등) → 25 신청처 한 문장. 마지막에 짧은 CTA 1회만(cta 필드).
5) caption: 설명란 3줄(① 결론+금액 ② 신청 방법 ③ 주의사항). hashtags 5개(#으로 시작).
6) fact_check: ["근거로 확인한 것 ...", "발행 전 확인할 것 ..."] 2~3개. sources: 실제로 쓴 근거 번호만.
7) title: 호기심 + 숫자(예: "12월 31일 마감, 난방비 지원금 3가지 한 번에 신청하는 법"). 40자 이내.

[문체 금지]
- "여러분", "지금부터", "알아보겠습니다", "이 영상에서는", "놀라운", "충격", "구독과 좋아요는" 금지.
- 추측·전망 금지. 확인되지 않은 수치는 "확인되지 않음"으로 남기고 fact_check에 적는다.
- 같은 문장 구조("~하면 됩니다") 3회 이상 반복 금지.
{fix}
[출력] 아래 스키마의 JSON만. 설명 문장 붙이지 말 것.
{SHORTS_SCHEMA}"""


def compact_prompt(draft: dict) -> str:
    rows = "\n".join(f"{i}. ({Y.count_chars_no_space(sc.get('narration',''))}자) {sc.get('narration','')}"
                      for i, sc in enumerate(draft.get("scenes") or [], 1))
    total = sum(Y.count_chars_no_space(sc.get("narration", "")) for sc in draft.get("scenes") or [])
    return f"""아래 세로 쇼츠 대본의 장면별 내레이션이 너무 길다. 뜻은 유지하고 길이만 줄여라.
- 장면 수({len(draft.get("scenes") or [])})와 순서를 그대로 둔다. card·image_prompt는 건드리지 않는다.
- 각 narration을 **9~14자(공백 제외)** 로. 합계 목표 280~350자(현재 {total}자).
- 숫자·금액·기관명·기한은 반드시 남긴다. 줄일 때는 수식어·군더더기를 덜어낸다.
- 해요체 한 문장. 문장이 안 줄면 두 장면으로 쪼개지 말고 표현을 압축한다.

[현재 대본]
{rows}

[출력 JSON만]
{{"scenes": [{{"i": 1, "narration": "..."}}]}}"""


def compact_shorts(draft: dict, models: list[str]) -> dict:
    """길이 초과분만 다시 줄이는 압축 패스(장면 수·카드·프롬프트는 유지)."""
    try:
        text, _ = Y.call_gemini(compact_prompt(draft), max_output_tokens=4000,
                                model_chain=models, temperature=0.4)
        data = Y.extract_json(text)
    except Exception as exc:  # noqa: BLE001
        print(f"    ! 압축 실패: {exc}", file=sys.stderr)
        return draft
    new = {int(x.get("i", 0)): (x.get("narration") or "").strip() for x in (data.get("scenes") or [])}
    if not new:
        return draft
    for i, sc in enumerate(draft.get("scenes") or [], 1):
        if new.get(i):
            sc["narration"] = new[i]
    return draft


def validate_shorts(draft: dict) -> list[str]:
    problems = []
    scenes = draft.get("scenes") or []
    if not isinstance(scenes, list) or len(scenes) < SHORTS_SCENES - 3 or len(scenes) > SHORTS_SCENES + 3:
        problems.append(f"scenes 개수가 {len(scenes)}개 — {SHORTS_SCENES}개(±3)로 맞춰라")
    total = 0
    short, long_ = 0, 0
    for i, sc in enumerate(scenes, 1):
        n = Y.count_chars_no_space(sc.get("narration", ""))
        total += n
        if n < 8:
            short += 1
        if n > 16:
            long_ += 1
        if not (sc.get("image_prompt") or "").strip():
            problems.append(f"{i}번 장면 image_prompt 없음")
            break
    if short:
        problems.append(f"너무 짧은 narration {short}개 — 장면당 9~14자")
    if long_ > 3:
        problems.append(f"16자를 넘긴 narration {long_}개 — 장면당 9~14자(문장을 쪼개라)")
    if total < 235:
        problems.append(f"전체 narration {total}자 — 280~350자로 늘려라")
    if total > 370:
        problems.append(f"전체 narration {total}자 — 280~350자로 줄여라(장면당 평균 12자)")
    if not (draft.get("hook_card") or "").strip():
        problems.append("hook_card 없음")
    if Y.count_chars_no_space(draft.get("hook_card", "")) > 18:
        problems.append("hook_card 18자 초과")
    if len(draft.get("hashtags") or []) < 3:
        problems.append("hashtags 3개 이상 필요")
    v = Y.find_violations(draft)
    if v:
        problems.append("금지 문자열/개인정보: " + ", ".join(v))
    return problems


def generate_shorts(topic: dict, sources: list[dict], shorts_ref: list[dict], models: list[str]) -> dict:
    recent = Y.recent_topics("shorts-info", days=14)
    fix_notes, best, best_problems = "", None, []
    for attempt in range(1, 4):
        print(f"  · 쇼츠 대본 시도 {attempt}", file=sys.stderr)
        text, model = Y.call_gemini(shorts_prompt(topic, sources, shorts_ref, recent, fix_notes),
                                    max_output_tokens=9000, model_chain=models, temperature=0.8)
        draft = Y.extract_json(text)
        problems = validate_shorts(draft)
        if best is None or len(problems) < len(best_problems):
            best, best_problems = draft, problems
        if not problems:
            break
        print("    ! " + " / ".join(problems[:4]), file=sys.stderr)
        if all("narration" in p for p in problems):
            break  # 길이 문제만이면 전체 재작성 대신 압축 패스로 넘긴다
        fix_notes = " / ".join(problems[:5])
    draft = best or {}
    # 길이 문제만 남았으면 한 번 더 압축 패스
    if draft.get("scenes") and any("narration" in p for p in best_problems):
        draft = compact_shorts(draft, models)
        best_problems = validate_shorts(draft)
    scenes = draft.get("scenes") or []
    total_chars = sum(Y.count_chars_no_space(s.get("narration", "")) for s in scenes)
    estimated = HOOK_SECONDS + sum(Y.spoken_seconds(s.get("narration", "")) for s in scenes)
    return {
        "kind": "shorts-info",
        "channel": "정보 채널",
        "title": draft.get("title", ""),
        "hook_card": draft.get("hook_card", ""),
        "hook_sub": draft.get("hook_sub", ""),
        "hook_seconds": HOOK_SECONDS,
        "scenes": [{"i": i + 1, "narration": s.get("narration", ""), "card": s.get("card", ""),
                    "image_prompt": s.get("image_prompt", ""), "seconds": SHORTS_SECONDS_PER_SCENE}
                   for i, s in enumerate(scenes)],
        "caption": draft.get("caption", ""),
        "hashtags": draft.get("hashtags", []),
        "cta": draft.get("cta", ""),
        "sources": [sources[int(str(i).lstrip("Ss")) - 1] for i in (draft.get("sources") or [])
                    if str(i).lstrip("Ss").isdigit() and 1 <= int(str(i).lstrip("Ss")) <= len(sources)],
        "fact_check": draft.get("fact_check", []),
        "quality": {
            "scene_count": len(scenes),
            "narration_chars": total_chars,
            "estimated_seconds": round(estimated, 1),
            "problems": best_problems,
            "model": model if scenes else "",
        },
    }


def _chip_text(draft: dict) -> str:
    tag = (draft.get("hashtags") or [""])[0].lstrip("#")
    return tag or "정보"


# ---------------------------------------------------------------- 롱폼
def longform_outline_prompt(topic: dict, sources: list[dict], recent: list[dict]) -> str:
    recent_txt = "\n".join(f"- {h['date']}: {h['title'][:70]}" for h in recent) or "- 없음"
    return f"""너는 한국 유튜브 '딥히스토리' 채널의 역사 다큐 작가다. 12~16분 롱폼 한 편을 설계한다.

[오늘의 주제]
- 분야: {topic.get('category','')}
- 벤치마크: 「{topic.get('title','')}」 {topic.get('channel','')} (조회수 {topic.get('views','?')})
- 참고 목록(제목만, 사실 근거 아님):
{format_sources(sources)}

[최근 14일 이미 다룬 주제 — 같은 소재 반복 금지]
{recent_txt}

[설계 규칙]
- 실제로 검증된 역사 사건·유물·지명만 쓴다. 연도·인물은 널리 확인된 것만. 인용문을 지어내지 않는다.
- 5개 챕터. 각 챕터는 '장면 하나 + 밝혀지는 사실 하나 + 남는 질문 하나' 구조.
- 도입 훅은 질문 하나로 시작하고, 흔한 "안녕하세요"·"오늘은 ~에 대해" 금지.
- 한국 시청자(40~60대) 대상. 과장·미스터리 연출은 최소화하고 사실의 낯설음을 보여준다.
- 제목은 40자 이내, 숫자나 지명 포함. 낚시성 "충격" 금지.

[출력 JSON만]
{{"title": "...", "hook": "도입 3~4문장(그대로 읽는 나레이션)", "thumbnail_text": "썸네일 문구 12자 이내",
 "chapters": [{{"no": 1, "title": "챕터 제목", "angle": "이 챕터가 밝히는 것 한 문장",
   "key_points": ["구체적 사실 1", "구체적 사실 2", "구체적 사실 3"]}}],
 "tags": ["태그1", "태그2", "태그3", "태그4", "태그5"],
 "verify_notes": ["발행 전 사람이 확인할 것 2~4개"]}}"""


def chapter_prompt(meta: dict, chapter: dict, prev_tail: str, fix_notes: str = "") -> str:
    fix = f"\n[직전 시도 지적] {fix_notes}\n" if fix_notes else ""
    others = "\n".join(f"{c['no']}. {c['title']} — {c['angle']}" for c in meta["chapters"])
    return f"""너는 한국 유튜브 '딥히스토리' 채널의 역사 다큐 나레이션 작가다.
영상 제목: 「{meta['title']}」
도입 훅: {meta['hook']}

[전체 5챕터 구조]
{others}

[지금 쓸 챕터]
{chapter['no']}장 「{chapter['title']}」
- 밝히는 것: {chapter['angle']}
- 반드시 넣을 사실: {' / '.join(chapter.get('key_points') or [])}

[앞 챕터 마지막 문장(이어받기)]
{prev_tail or '(첫 챕터 — 도입 훅 다음 문장으로 자연스럽게 이어라)'}

[규칙]
- 나레이션 900~1,200자(공백 제외), 문단 4개 이상. '~습니다/~ㅂ니다'체. 한 문단 3~4문장.
- 검증된 사실만. 불확실하면 "기록에 따르면", "전해진다"로 쓰고 verify_notes에 남긴다.
- 구체적 장면: 유물·발굴지·연도·숫자·인물의 행동을 하나 이상 넣는다.
- 추측을 단정하지 않는다. "~라는 주장도 있다"와 "확인된 사실"을 구분한다.
- 상투적 도입("자, 그럼", "지금부터") 금지. 챕터 끝은 다음 챕터로 넘기는 한 문장.
- image_prompts: 이 챕터 나레이션에서 화면에 걸 5개 장면. 각 {{"anchor": "나레이션 속 6~14자 구절", "prompt": "영어 1~2문장, 영화적 다큐 스틸, 16:9, 글자·로고 금지"}}
{fix}
[출력 JSON만]
{{"heading": "챕터 소제목(20자 이내)", "narration": "...", "verify_notes": ["..."], "image_prompts": [{{"anchor": "...", "prompt": "..."}}]}}"""


def generate_longform(topic: dict, sources: list[dict], models: list[str]) -> dict:
    recent = Y.recent_topics("longform-history", days=14)
    text, model = Y.call_gemini(longform_outline_prompt(topic, sources, recent),
                                max_output_tokens=6000, model_chain=models, temperature=0.9)
    meta = Y.extract_json(text)
    chapters = meta.get("chapters") or []
    if len(chapters) < 3:
        raise RuntimeError(f"챕터 구성이 부족합니다({len(chapters)}개)")
    meta["chapters"] = chapters[:6]
    result = {
        "kind": "longform-history",
        "channel": "Deep History",
        "title": meta.get("title", ""),
        "hook": meta.get("hook", ""),
        "thumbnail_text": meta.get("thumbnail_text", ""),
        "tags": (meta.get("tags") or [])[:5],
        "verify_notes": meta.get("verify_notes") or [],
        "chapters": [],
        "sources": sources[:6],
    }
    prev_tail = ""
    for ch in meta["chapters"]:
        narration, notes, images, used_model = "", [], [], ""
        fix_notes = ""
        for attempt in range(1, 4):
            print(f"  · 롱폼 {ch.get('no')}장 시도 {attempt}", file=sys.stderr)
            t, used_model = Y.call_gemini(chapter_prompt(meta, ch, prev_tail, fix_notes),
                                          max_output_tokens=9000, model_chain=models, temperature=0.9)
            data = Y.extract_json(t)
            narration = (data.get("narration") or "").strip()
            n = Y.count_chars_no_space(narration)
            if n >= 800 and (data.get("image_prompts") or []):
                notes = data.get("verify_notes") or []
                images = data.get("image_prompts") or []
                ch["heading"] = _clean_heading(data.get("heading") or ch.get("title", ""), ch.get("no"))
                break
            fix_notes = (f"분량 {n}자로 부족(900~1,200자 필요, 문단 4개 이상)" if n < 800
                         else "image_prompts 5개 필요")
        ch_chars = Y.count_chars_no_space(narration)
        result["chapters"].append({
            "no": ch.get("no", len(result["chapters"]) + 1),
            "title": ch.get("title", ""),
            "heading": _clean_heading(ch.get("heading") or ch.get("title", ""), ch.get("no")),
            "angle": ch.get("angle", ""),
            "narration": narration,
            "chars": ch_chars,
            "estimate_seconds": round(Y.spoken_seconds(narration), 1),
            "verify_notes": notes,
            "image_prompts": images[:6],
            "model": used_model,
        })
        sentences = re.split(r"(?<=[.!?])\s+", narration.strip())
        prev_tail = " ".join(sentences[-2:])[-160:]
    total_chars = sum(c["chars"] for c in result["chapters"]) + Y.count_chars_no_space(result["hook"])
    result["quality"] = {
        "chapters": len(result["chapters"]),
        "chars": total_chars,
        "estimated_minutes": round(total_chars / 5.2 / 60, 1),
        "problems": [] if total_chars >= 4000 else [f"전체 분량 {total_chars}자 — 4,000자 이상 권장"],
        "model": model,
    }
    v = Y.find_violations(result)
    if v:
        result["quality"]["problems"].append("금지 문자열/개인정보: " + ", ".join(v))
    return result


# ---------------------------------------------------------------- 출력 파일
def write_shorts(draft: dict, out_dir: Path) -> list[str]:
    Y.ensure_dir(out_dir)
    written = []
    scenes = draft["scenes"]
    durations = [SHORTS_SECONDS_PER_SCENE] * len(scenes)
    chip = _chip_text(draft)
    Y.write_json(out_dir / "draft.json", draft)
    written.append("draft.json")

    Y.write_shorts_ass(out_dir / "subtitles.ass", scenes, durations, offset=HOOK_SECONDS, chip="",
                       timing_note="2초 컷 기준 자막(음성 없음). render_shorts.py가 음성 길이에 맞춰 다시 쓴다.")
    written.append("subtitles.ass")

    prompts = {
        "kind": "shorts-image-prompts",
        "style_suffix": "vertical 9:16, cinematic documentary still, natural light, Korean everyday setting, "
                        "no text, no logo, no watermark, no close-up faces",
        "cuts": [{"scene": s["i"], "at_seconds": round(HOOK_SECONDS + SHORTS_SECONDS_PER_SCENE * (i), 1),
                  "card": s.get("card", ""), "prompt": s.get("image_prompt", "")}
                 for i, s in enumerate(scenes)],
    }
    Y.write_json(out_dir / "image-prompts.json", prompts)
    written.append("image-prompts.json")

    total = HOOK_SECONDS + sum(durations)
    md = [f"# 🎬 {draft.get('title','')}", "",
          f"- 채널: {draft.get('channel','')} · 목표 길이 45~55초 (2초 컷 {len(scenes)}개 + 결론 카드 {HOOK_SECONDS}초)",
          f"- 예상 길이: {total:.1f}초 (음성 없는 기본 컷 기준) / 나레이션 {draft['quality']['narration_chars']}자",
          f"- 결론 카드(0~1.5초): **{draft.get('hook_card','')}**", "",
          "## 대본·컷 표", "", Y.script_table_markdown(scenes, durations, offset=HOOK_SECONDS), "",
          "## 설명란", "", draft.get("caption", ""), "",
          " ".join(draft.get("hashtags") or []), "",
          f"CTA: {draft.get('cta','')}", "",
          "## 사실 확인", ""] + [f"- {x}" for x in (draft.get("fact_check") or ["-"])] + ["",
          "## 근거", ""] + [f"- {s.get('title','')} — {s.get('url','')}" for s in (draft.get("sources") or [])]
    if draft["quality"].get("problems"):
        md += ["", "## ⚠️ 검수 경고", ""] + [f"- {p}" for p in draft["quality"]["problems"]]
    (out_dir / "script.md").write_text("\n".join(md) + "\n", encoding="utf-8")
    written.append("script.md")

    copy = [f"제목: {draft.get('title','')}", "", "설명란:", draft.get("caption", ""), "",
            " ".join(draft.get("hashtags") or []), "",
            f"고정 댓글/CTA: {draft.get('cta','')}"]
    (out_dir / "title-caption.txt").write_text("\n".join(copy) + "\n", encoding="utf-8")
    written.append("title-caption.txt")
    return written


def _clean_heading(text: str, no=None) -> str:
    """'1장. 황해도…' 처럼 장 번호가 중복되지 않게 앞머리를 떼어낸다."""
    t = (text or "").strip()
    t = re.sub(r"^제?\s*\d+\s*장[.\s:·-]*", "", t).strip()
    t = re.sub(r"^\d+[.)]\s*", "", t).strip()
    return t or (f"{no}장" if no else "챕터")


def _fmt_timecode(seconds: float) -> str:
    m, s = int(seconds // 60), int(seconds % 60)
    return f"{m:02d}:{s:02d}"


def write_longform(draft: dict, out_dir: Path) -> list[str]:
    Y.ensure_dir(out_dir)
    written = []
    Y.write_json(out_dir / "draft.json", draft)
    written.append("draft.json")

    images = []
    scene_no = 0
    for ch in draft["chapters"]:
        for ip in ch.get("image_prompts") or []:
            scene_no += 1
            images.append({"scene": scene_no, "chapter": ch["no"], "anchor": ip.get("anchor", ""),
                           "prompt": ip.get("prompt", "")})
    Y.write_json(out_dir / "image-prompts.json", {
        "kind": "longform-image-prompts",
        "style_suffix": "cinematic documentary still, 16:9, film grain, no text, no logo, no watermark",
        "scenes": images,
    })
    written.append("image-prompts.json")

    hook_s = Y.spoken_seconds(draft.get("hook", ""))
    tc, acc = [], 0.0
    tc.append(f"00:00 오프닝")
    acc += hook_s
    for ch in draft["chapters"]:
        tc.append(f"{_fmt_timecode(acc)} {ch['no']}장 {ch['heading']}")
        acc += ch.get("estimate_seconds", 0)
    description = [
        draft.get("title", ""), "",
        (draft.get("hook", "")[:120] + "…") if draft.get("hook") else "", "",
        "목차", *tc, "",
        "이 영상은 AI 초안입니다. 사실 확인과 문장 다듬기 후 발행합니다.", "",
        " ".join(f"#{t.replace(' ', '')}" for t in (draft.get("tags") or [])), "",
        "참고 자료", *[f"- {s.get('title','')} {s.get('url','')}" for s in (draft.get("sources") or [])],
    ]
    (out_dir / "description.md").write_text("\n".join(description) + "\n", encoding="utf-8")
    written.append("description.md")

    (out_dir / "tags.txt").write_text(", ".join(draft.get("tags") or []) + "\n", encoding="utf-8")
    written.append("tags.txt")

    md = [f"# 🏛️ {draft.get('title','')}", "",
          f"- 채널: {draft.get('channel','')} · 챕터 {len(draft['chapters'])}개 · "
          f"{draft['quality']['chars']}자 · 예상 {draft['quality']['estimated_minutes']}분",
          f"- 썸네일 문구: **{draft.get('thumbnail_text','')}**", "",
          "## 도입 훅", "", draft.get("hook", ""), ""]
    for ch in draft["chapters"]:
        md += [f"## {ch['no']}장. {ch['heading']}", "",
               f"_{ch.get('angle','')}_ · {ch['chars']}자 · 예상 {_fmt_timecode(ch.get('estimate_seconds',0))}", "",
               ch.get("narration", ""), ""]
        if ch.get("verify_notes"):
            md += ["확인 필요: " + " / ".join(ch["verify_notes"]), ""]
    md += ["## 발행 전 확인", ""] + [f"- {x}" for x in (draft.get("verify_notes") or ["-"])]
    if draft["quality"].get("problems"):
        md += ["", "## ⚠️ 검수 경고", ""] + [f"- {p}" for p in draft["quality"]["problems"]]
    (out_dir / "script.md").write_text("\n".join(md) + "\n", encoding="utf-8")
    written.append("script.md")
    return written


def write_index(date: str, shorts: dict | None, longform: dict | None, errors: list[dict],
                meta: dict) -> None:
    out = Y.ensure_dir(Y.YT_DIR / date)
    lines = [f"# 🎬 유튜브 초안 — {date}", "",
             f"- 생성: {meta.get('generated_at','')} · 소요 {meta.get('elapsed_seconds',0):.0f}초 · 모델 {meta.get('models','')}",
             ""]
    if shorts:
        sc = shorts["quality"]
        lines += ["## 📱 정보 채널 쇼츠 (`shorts-info/`)", "",
                  f"- 제목: **{shorts.get('title','')}**",
                  f"- 결론 카드: {shorts.get('hook_card','')}",
                  f"- 장면 {sc['scene_count']}개 · 나레이션 {sc['narration_chars']}자 · 기본 컷 {HOOK_SECONDS + SHORTS_SECONDS_PER_SCENE * sc['scene_count']:.0f}초",
                  "- 파일: `draft.json` `subtitles.ass` `image-prompts.json` `script.md` `title-caption.txt` `shorts.mp4`",
                  ""]
    if longform:
        lf = longform["quality"]
        lines += ["## 🏛️ 딥히스토리 롱폼 (`longform-history/`)", "",
                  f"- 제목: **{longform.get('title','')}**",
                  f"- 챕터 {lf['chapters']}개 · {lf['chars']}자 · 예상 {lf['estimated_minutes']}분",
                  f"- 태그: {', '.join(longform.get('tags') or [])}",
                  "- 파일: `draft.json` `script.md` `description.md` `tags.txt` `image-prompts.json`",
                  ""]
    if meta.get("skipped_duplicates"):
        lines += ["## 중복으로 건너뛴 주제", ""] + [
            f"- {x['title'][:70]} (유사도 {x['similarity']})" for x in meta["skipped_duplicates"]] + [""]
    if errors:
        lines += ["## ❌ 실패", ""] + [f"- {e['item']}: {e['error'][:200]}" for e in errors] + [""]
    if meta.get("reused"):
        lines += ["## 이번 실행에서 다시 만들지 않은 초안", ""] + [
            f"- {r} (기존 파일 그대로)" for r in meta["reused"]] + [""]
    if meta.get("warnings"):
        lines += ["## ⚠️ 참고", ""] + [f"- {w}" for w in meta["warnings"]] + [""]
    (out / "index.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
    Y.write_json(out / "run-meta.json", {**meta, "errors": errors})


# ---------------------------------------------------------------- main
def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--date", default=os.environ.get("DRAFT_DATE") or Y.today_kst())
    ap.add_argument("--only", default="all", choices=["all", "shorts", "longform"])
    ap.add_argument("--no-news", action="store_true", help="구글 뉴스 RSS 없이 레이더 자료만 사용")
    ap.add_argument("--model", default=os.environ.get("GEMINI_MODEL", "").strip())
    args = ap.parse_args()

    models = ([args.model] if args.model else []) + [m for m in Y.MODEL_CHAIN if m != args.model]
    started = time.time()
    categories, shorts_ref_map, radar_ts = Y.load_radar_youtube()
    if not categories:
        print("::error::레이더 자료(radar-youtube.json/md)를 읽지 못했습니다.", file=sys.stderr)
        return 2
    print(f"레이더: {radar_ts} · 분야 {list(categories)}", file=sys.stderr)

    out_root = Y.ensure_dir(Y.YT_DIR / args.date)
    log: dict = {"notes": [], "warnings": []}
    errors: list[dict] = []
    shorts_draft = longform_draft = None
    used_models: list[str] = []

    if args.only in ("all", "shorts"):
        try:
            cands = Y.pick_candidates(categories, Y.SHORTS_CATEGORY_PRIORITY)
            topic = choose_topic(cands, "shorts-info", log)
            print(f"쇼츠 주제: {topic.get('title','')[:70]}", file=sys.stderr)
            sources = build_sources(topic, categories, use_news=not args.no_news)
            shorts_draft = generate_shorts(topic, sources, shorts_ref_map.get(topic.get("category"), []), models)
            shorts_draft["topic"] = {k: topic.get(k) for k in ("title", "url", "channel", "category", "views", "subscriber", "published")}
            shorts_draft["date"] = args.date
            shorts_draft["generated_at"] = Y.kst_now().isoformat(timespec="seconds")
            files = write_shorts(shorts_draft, out_root / "shorts-info")
            used_models.append(shorts_draft["quality"].get("model", ""))
            print(f"  ✓ shorts-info: {', '.join(files)}", file=sys.stderr)
        except Exception as exc:  # noqa: BLE001
            errors.append({"item": "shorts-info", "error": f"{type(exc).__name__}: {exc}"})
            print(f"  ✗ shorts-info 실패: {exc}", file=sys.stderr)

    if args.only in ("all", "longform"):
        try:
            cands = Y.pick_candidates(categories, Y.LONGFORM_CATEGORY_PRIORITY)
            topic = choose_topic(cands, "longform-history", log)
            print(f"롱폼 주제: {topic.get('title','')[:70]}", file=sys.stderr)
            sources = build_sources(topic, categories, use_news=not args.no_news)
            longform_draft = generate_longform(topic, sources, models)
            longform_draft["topic"] = {k: topic.get(k) for k in ("title", "url", "channel", "category", "views", "published")}
            longform_draft["date"] = args.date
            longform_draft["generated_at"] = Y.kst_now().isoformat(timespec="seconds")
            files = write_longform(longform_draft, out_root / "longform-history")
            used_models.append(longform_draft["quality"].get("model", ""))
            print(f"  ✓ longform-history: {', '.join(files)}", file=sys.stderr)
        except Exception as exc:  # noqa: BLE001
            errors.append({"item": "longform-history", "error": f"{type(exc).__name__}: {exc}"})
            print(f"  ✗ longform-history 실패: {exc}", file=sys.stderr)

    # 부분 실행(--only)일 때 나머지 초안은 기존 파일을 그대로 목차에 싣는다.
    reused = []
    if shorts_draft is None and (out_root / "shorts-info" / "draft.json").exists():
        shorts_draft = Y.read_json(out_root / "shorts-info" / "draft.json")
        reused.append("shorts-info")
    if longform_draft is None and (out_root / "longform-history" / "draft.json").exists():
        longform_draft = Y.read_json(out_root / "longform-history" / "draft.json")
        reused.append("longform-history")

    meta = {
        "date": args.date,
        "mode": args.only,
        "reused": reused,
        "generated_at": Y.kst_now().isoformat(timespec="seconds"),
        "elapsed_seconds": round(time.time() - started, 1),
        "radar_generated_at": radar_ts,
        "models": ", ".join(sorted({m for m in used_models if m})),
        "notes": log["notes"],
        "warnings": log["warnings"],
        "skipped_duplicates": log.get("skipped_duplicates", []),
    }
    write_index(args.date, shorts_draft, longform_draft, errors, meta)
    print(f"완료: {out_root} · 오류 {len(errors)}건 · {time.time() - started:.0f}초", file=sys.stderr)
    return 1 if errors else 0


if __name__ == "__main__":
    sys.exit(main())
