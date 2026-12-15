#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""구글 블로그 글 생성 전략 — 빈집 키워드 100개 로드맵 · 4편 묶음 · 연도 고정 · 주제 중복 방지.

`auto_publish_blogger.py` 가 쓰는 판단 규칙만 모아 둔 모듈이다(네트워크 없음 — 시험하기 쉽다).

1) 로드맵(blogger_keywords_100.json): 블로그별 빈집 롱테일 키워드. 아직 안 쓴 것부터 꺼낸다.
2) 4편 묶음: 같은 키워드를 네 각도(원인 → 구별법 → 혜택/가격 → 실전대응)로 쪼갠다.
3) 연도 고정: 2026년 기준. 2023·2024년을 현재 기준처럼 쓰면 잡아낸다(2026-12-11 사용자 지시).
4) 중복 방지: 이미 발행한 글 제목과 같은 대상·같은 결론이면 새 글로 치지 않는다.
"""
from __future__ import annotations

import json
import re
from pathlib import Path

ROADMAP_PATH = Path(__file__).with_name("blogger_keywords_100.json")

# 2026년 고정 — 실행 연도가 더 크면 그 해를 쓰되, 2026 아래로는 내려가지 않는다.
BASE_YEAR = 2026
STALE_YEARS = (2023, 2024)          # 이 두 해를 '현재 기준'처럼 쓰면 반려(사용자 지시 2026-12-11)

# 4편 묶음 각도 — 사용자가 정한 순서 그대로: 원인 · 구별법 · 혜택/가격 · 실전대응
SERIES_ANGLES = [
    ("원인", "왜 이런 일이 생기는지, 제도·구조·수치로 원인을 파고든다",
     "독자가 '왜 나에게 이런 일이'라고 느끼는 지점에서 시작해 원인을 3~4개로 나눠 설명한다."),
    ("구별법", "헷갈리는 두 가지를 어떻게 구별하는지, 판별 기준을 준다",
     "비슷해 보이는 A와 B(대상·유형·조건)를 나란히 놓고, 어느 쪽인지 30초 안에 판별하는 기준을 준다."),
    ("혜택/가격", "얼마를 받고 얼마를 내는지, 금액과 조건을 계산한다",
     "금액·한도·요율을 숫자로 놓고 '내 경우 얼마'를 계산한다. 계산 예시를 최소 2개 넣는다."),
    ("실전대응", "지금 무엇을 어떤 순서로 해야 하는지, 실행 순서를 준다",
     "오늘·이번 주·마감 전에 할 일을 순서대로 놓는다. 서류·창구·기한을 구체적으로 적는다."),
]


def load_roadmap(path: Path | None = None) -> list[dict]:
    p = Path(path or ROADMAP_PATH)
    data = json.loads(p.read_text(encoding="utf-8"))
    items = data.get("keywords") if isinstance(data, dict) else data
    return [x for x in (items or []) if isinstance(x, dict) and x.get("keyword")]


def roadmap_for(blog_id: str, used: list[str] | None = None, limit: int = 0) -> list[dict]:
    """그 블로그의 로드맵 키워드 중 아직 안 쓴 것(로드맵 순서 유지)."""
    used_set = {str(u).strip().lower() for u in (used or [])}
    out = [x for x in load_roadmap()
           if x.get("blog") == blog_id and str(x.get("keyword", "")).strip().lower() not in used_set]
    return out[:limit] if limit else out


def series_plan(keyword: str, blog_id: str = "") -> list[dict]:
    """같은 키워드를 네 각도로 쪼갠 4편 계획(발행은 하지 않는다 — 초안 4개를 만든다)."""
    keyword = (keyword or "").strip()
    plan = []
    for i, (name, desc, how) in enumerate(SERIES_ANGLES, 1):
        plan.append({
            "no": i,
            "angle": name,
            "angle_desc": desc,
            "keyword": keyword,
            "blog": blog_id,
            "label": f"{i}-{name}",
            "prompt_block": series_prompt_block(name, desc, how, keyword, i),
        })
    return plan


def series_prompt_block(angle: str, desc: str, how: str, keyword: str, no: int) -> str:
    """한 편에만 붙는 지시문 — 4편이 서로 같은 글을 베끼지 않게 역할을 못 박는다."""
    return (
        f"\n[4편 묶음 {no}/4 — 이 글의 각도: {angle}]\n"
        f"- 이 묶음은 '{keyword}' 하나를 네 각도로 나눈 시리즈다. 이 글은 그중 **{angle}** 편이다.\n"
        f"- 이 편이 답할 것: {desc}.\n"
        f"- 쓰는 법: {how}\n"
        "- 다른 편(원인·구별법·혜택/가격·실전대응)의 내용을 미리 다 설명하지 않는다. "
        "다른 편에서 다룰 부분은 한 문장으로만 짚고 넘어간다.\n"
        f"- 제목에 '{angle}'의 관점이 드러나게 쓴다(예: 원인 편이면 '~하는 이유', "
        "구별법 편이면 '~와 ~ 구별', 혜택/가격 편이면 '얼마', 실전대응 편이면 '순서·서류·기한').\n"
    )


def current_year() -> int:
    from datetime import datetime, timedelta, timezone
    return max(BASE_YEAR, datetime.now(timezone(timedelta(hours=9))).year)


YEAR_RE = re.compile(r"(20\d{2})\s*년")


def stale_year_hits(text: str) -> list[str]:
    """2023·2024년이 '현재 기준'처럼 들어간 자리(문장 단위)를 돌려준다."""
    out = []
    for sent in re.split(r"(?<=[.!?。])\s+|\n", text or ""):
        years = {int(y) for y in YEAR_RE.findall(sent)}
        if years & set(STALE_YEARS):
            s = sent.strip()
            if s and s not in out:
                out.append(s)
    return out[:6]


def stale_year_rewrite_prompt(sentences: list[str]) -> str:
    return (
        f"다음 문장들에 {', '.join(str(y) + '년' for y in STALE_YEARS)}이 '지금 기준'처럼 들어갔다. "
        f"올해는 {current_year()}년이다. 뜻을 유지하면서 (1) 해가 굳이 필요 없는 문장은 해를 빼고, "
        f"(2) 제도가 그 해에 시행됐다는 과거 사실이면 '예전에'·'도입 당시'처럼 과거임이 드러나게 고친다. "
        "숫자·기관명은 바꾸지 않는다.\n\n"
        + "\n".join(f"{i + 1}. {t}" for i, t in enumerate(sentences))
        + '\n\n[출력] JSON 하나만: {"rewrites": [{"old": "고치기 전", "new": "고친 문장"}]}'
    )


# ---------------------------------------------------------------- 주제 중복 방지
STOPWORDS = {"2026", "2027", "년", "월", "일", "원", "만원", "억", "가지", "방법", "기준", "정리",
             "확인", "체크", "전에", "이후", "때", "경우", "위해", "대한", "관련", "총정리"}


def norm_title(title: str) -> str:
    return re.sub(r"[^0-9a-z가-힣]+", "", (title or "").lower())


def title_tokens(title: str) -> set[str]:
    words = re.findall(r"[가-힣]{2,}|[a-zA-Z]{3,}|\d{4}", (title or "").lower())
    return {w for w in words if w not in STOPWORDS}


def title_similarity(a: str, b: str) -> float:
    """겹치는 핵심 단어 비율(작은 쪽 기준) — 같은 대상·같은 결론의 글을 잡는다."""
    ta, tb = title_tokens(a), title_tokens(b)
    if not ta or not tb:
        return 0.0
    shared = ta & tb
    if len(shared) < 2:
        return 0.0
    return len(shared) / min(len(ta), len(tb))


def duplicate_title(title: str, titles: list[str], threshold: float = 0.7) -> str:
    """이미 쓴 제목과 사실상 같은 글이면 그 제목을, 아니면 빈 문자열을 돌려준다."""
    nt = norm_title(title)
    if not nt:
        return ""
    for old in titles or []:
        if not old:
            continue
        if norm_title(old) == nt:
            return old
        if title_similarity(title, old) >= threshold:
            return old
    return ""


def split_series_title(title: str, angle: str) -> str:
    """시리즈 제목에 각도 표시가 없으면 뒤에 붙인다(검색어는 앞부분 유지)."""
    if not title:
        return title
    if angle and angle not in title:
        return f"{title} — {angle}"
    return title
