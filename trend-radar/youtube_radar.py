#!/usr/bin/env python3
"""📡 유튜브 소형 채널 떡상 레이더

'구독자는 작은데 조회수가 터진' 최근 7일 영상을 분야별로 뽑아
`work/trend-radar/output/radar-youtube.md`(사람용)와 `radar-youtube.json`(자동화용)을 만든다.

수집 방식 (API 키 불필요)
  · 유튜브 내부 검색 API(youtubei/v1/search)에 '이번 주 + 조회수순' 필터로 질의
  · 영상별 제목·URL·채널·구독자·조회수·업로드 시각·길이 수집
  · 구독자 수는 채널 검색 결과의 '구독자 N만명' 표기에서 읽고 7일 캐시
  · 쇼츠는 검색 결과의 쇼츠 선반에서 최근 7일·조회수 급등만 추려 참고로 붙임

핵심 지표
  · 구독자 대비 조회수 배수 = views / subscribers
  · 시간당 조회수 = views / hours_since_upload
  · 구독자 5만 이하 우선, 구독자 미공개/0은 별도 표기 후 시간당 조회수로 평가
"""
from __future__ import annotations

import argparse
import json
import math
import re
import sys
import time
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import radar_lib as R                                    # noqa: E402

INNERTUBE = ("https://www.youtube.com/youtubei/v1/search"
             "?key=AIzaSyAO_FJ2SlqU8Q4STEHLGCilw_Y9_11qcW8&prettyPrint=false")
CLIENT = {"clientName": "WEB", "clientVersion": "2.20241126.01.00",
          "hl": "ko", "gl": "KR"}
SP_WEEK_VIEWS = "CAMSBAgDEAE"      # 이번 주 + 조회수순 + 동영상
SP_SHORTS = "EgIYAQ%3D%3D"         # 쇼츠
SP_CHANNEL = "EgIQAg%3D%3D"        # 채널

# 본인 채널 — 벤치마킹 대상에서 제외
OWN_CHANNELS = {
    "UC3a-1idgy_VQ5XyWawJqi0A": "정보 채널",
    "UCOWqbl7rSHM5W-Yxy1jsitQ": "The Retirement Channel",
    "UCZC-utmDdXvr34A0-pLtjtw": "VITAL YEARS",
    "UCdyl4VMdWnGqvxGd0YGdQEg": "AI 펫하우스",
    "UCkUIm6zhpYFGL03wvWYXaTg": "Deep History",
    "UCrKeFbBUe1G8fSnDC8Xsotw": "시츄 쫑이월드",
}

CATEGORIES = {
    "생활정보·지원금·절약": {
        "emoji": "📋",
        "mine": "정보 채널",
        "queries": ["정부지원금 신청 방법", "생활비 절약 꿀팁", "환급금 조회 신청"],
    },
    "은퇴·연금·재테크": {
        "emoji": "🏦",
        "mine": "The Retirement Channel",
        "queries": ["노후 준비 연금", "퇴직연금 IRP 수령", "은퇴 후 재테크"],
    },
    "건강·시니어": {
        "emoji": "🩺",
        "mine": "VITAL YEARS",
        "queries": ["중년 건강 관리", "시니어 근력 운동", "혈당 관리 방법"],
    },
    "역사·미스터리": {
        "emoji": "🏛️",
        "mine": "Deep History",
        "queries": ["역사 미스터리", "실화 사건 다큐", "조선 역사 비화"],
    },
    "반려견·시츄": {
        "emoji": "🐶",
        "mine": "시츄 쫑이월드 · AI 펫하우스",
        "queries": ["시츄 키우기", "강아지 훈련 방법", "반려견 건강 관리"],
    },
}

SMALL_CHANNEL = 50_000          # 이 아래를 '소형 채널'로 본다
BIG_CHANNEL = 500_000           # 이 위는 참고용으로만
TOP_PER_CATEGORY = 5
TOP_SHORTS = 2                  # 분야별 쇼츠 참고 개수


# ---------------------------------------------------------------- 유튜브 호출
def find_all(obj, key: str, out: list) -> list:
    if isinstance(obj, dict):
        if key in obj:
            out.append(obj[key])
        for v in obj.values():
            find_all(v, key, out)
    elif isinstance(obj, list):
        for v in obj:
            find_all(v, key, out)
    return out


def text_of(node) -> str:
    if isinstance(node, dict):
        if "simpleText" in node:
            return node["simpleText"]
        if "runs" in node:
            return "".join(r.get("text", "") for r in node["runs"])
    if isinstance(node, str):
        return node
    return ""


def yt_search(sess, query: str, params: str) -> dict | None:
    body = {"context": {"client": CLIENT}, "query": query, "params": params}
    return R.http_post_json(sess, INNERTUBE, body, timeout=30, retries=2)


def videos_from(payload: dict) -> list[dict]:
    out: list[dict] = []
    for v in find_all(payload, "videoRenderer", []):
        title = text_of(v.get("title"))
        vid = v.get("videoId")
        owner = v.get("ownerText") or {}
        runs = owner.get("runs") or []
        channel = runs[0].get("text", "") if runs else ""
        cid = ""
        try:
            cid = runs[0]["navigationEndpoint"]["browseEndpoint"]["browseId"]
        except Exception:                                # noqa: BLE001
            cid = ""
        views = R.parse_count(text_of(v.get("viewCountText")))
        if views is None:
            views = R.parse_count(text_of(v.get("shortViewCountText")))
        published = text_of(v.get("publishedTimeText"))
        hours = R.parse_relative_time(published)
        length = text_of(v.get("lengthText"))
        if not (vid and title):
            continue
        out.append({
            "video_id": vid,
            "title": title,
            "url": f"https://www.youtube.com/watch?v={vid}",
            "channel": channel,
            "channel_id": cid,
            "views": views,
            "published": published,
            "hours": hours,
            "duration": length,
            "seconds": R.parse_duration_seconds(length),
        })
    return out


def shorts_from(payload: dict) -> list[dict]:
    out: list[dict] = []
    for s in find_all(payload, "shortsLockupViewModel", []):
        acc = s.get("accessibilityText") or ""
        vid = ""
        try:
            vid = s["onTap"]["innertubeCommand"]["reelWatchEndpoint"]["videoId"]
        except Exception:                                # noqa: BLE001
            m = re.search(r"^(?:shorts-shelf-item-)?([\w-]{11})$", s.get("entityId", ""))
            vid = m.group(1) if m else ""
        if not vid:
            continue
        parts = [p.strip() for p in acc.split(",")]
        title = parts[0] if parts else ""
        views = None
        hours = None
        for p in parts:
            if "조회수" in p and views is None:
                views = R.parse_count(p)
            if "전" in p and hours is None:
                hours = R.parse_relative_time(p)
        out.append({
            "video_id": vid,
            "title": title,
            "url": f"https://www.youtube.com/shorts/{vid}",
            "views": views,
            "published": "", "hours": hours,
            "duration": "shorts", "seconds": 60, "is_short": True,
        })
    return out


class SubsCache:
    """채널 구독자 수 캐시(7일). 채널 검색 결과의 '구독자 N만명' 표기를 읽는다."""

    def __init__(self, sess, ttl_days: float = 7):
        self.sess = sess
        self.ttl = ttl_days * 86400
        self.cache = R.load_cache("yt_subs.json")
        self.calls = 0

    def get(self, channel_id: str, channel_name: str) -> tuple[int | None, str]:
        if not channel_id:
            return None, "채널ID 없음"
        hit = self.cache.get(channel_id)
        if hit and time.time() - hit.get("t", 0) < self.ttl:
            return hit.get("subs"), hit.get("kind", "")
        if not channel_name:
            return None, "채널명 없음"
        payload = yt_search(self.sess, channel_name, SP_CHANNEL)
        self.calls += 1
        R.polite_sleep(0.4, 0.8)
        subs, kind = None, "미확인"
        if payload:
            for ch in find_all(payload, "channelRenderer", []):
                if ch.get("channelId") == channel_id:
                    raw = text_of(ch.get("videoCountText") or {})
                    subs = R.parse_count(raw)
                    kind = "확인" if subs else "미공개"
                    break
        self.cache[channel_id] = {"t": time.time(), "subs": subs, "kind": kind,
                                  "name": channel_name}
        return subs, kind

    def save(self) -> None:
        R.save_cache("yt_subs.json", self.cache)


def enrich_short(sess, short: dict, subs: SubsCache) -> dict:
    """쇼츠는 검색 결과에 채널이 없어 영상 페이지에서 채널·정확한 조회수를 보완."""
    try:
        r = sess.get(f"https://www.youtube.com/shorts/{short['video_id']}", timeout=25)
    except Exception:                                    # noqa: BLE001
        return short
    if r.status_code != 200:
        _ = r                                          # noqa: F841
        return short
    m = re.search(r'"ownerChannelName":"([^"]+)"', r.text)
    if m:
        short["channel"] = m.group(1)
    cid = re.search(r'"channelId":"(UC[\w-]{22})"', r.text)
    if cid:
        short["channel_id"] = cid.group(1)
    vc = re.search(r'"viewCount":"(\d+)"', r.text)
    if vc:
        short["views"] = int(vc.group(1))
    return short


# ---------------------------------------------------------------- 점수
def score_video(v: dict) -> dict:
    ratio = None
    subs = v.get("subs")
    if subs and subs > 0 and v.get("views") is not None:
        ratio = v["views"] / subs
    vph = None
    if v.get("hours") and v["hours"] > 0 and v.get("views") is not None:
        vph = v["views"] / v["hours"]

    rec_n = max(0.0, 1.0 - (v.get("hours") or 168) / 168)
    if ratio is not None:
        ratio_n = min(math.log10(1 + ratio) / math.log10(51), 1.0)   # 50배=만점
    else:
        ratio_n = 0.35                                               # 사전확률
    vph_n = min(math.log10(1 + (vph or 0)) / 4.0, 1.0)                # 1만/h=만점
    v["ratio"] = round(ratio, 2) if ratio is not None else None
    v["vph"] = round(vph, 1) if vph is not None else None
    v["score"] = round(100 * (0.55 * ratio_n + 0.30 * vph_n + 0.15 * rec_n), 1)
    if subs is None:
        v["tier"] = "구독자 미공개"
    elif subs <= SMALL_CHANNEL:
        v["tier"] = "소형"
    elif subs <= BIG_CHANNEL:
        v["tier"] = "중형"
    else:
        v["tier"] = "대형(참고)"
    return v


def patterns(items: list[dict]) -> list[str]:
    if not items:
        return []
    n = len(items)
    with_num = sum(1 for i in items if re.search(r"\d", i["title"]))
    question = sum(1 for i in items if re.search(r"[?？]|까\?|나\?|는가|을까", i["title"]))
    strong = sum(1 for i in items if re.search(
        r"충격|결국|이유|진짜|최초|폭로|공개|비밀|경고|논란|반전|실화|끝났|사라|위험|몰랐", i["title"]))
    shorts = sum(1 for i in items if i.get("seconds") and i["seconds"] <= 61)
    lens = [i["title"] for i in items]
    avg_len = sum(len(t) for t in lens) / n
    durs = [i["seconds"] for i in items if i.get("seconds") and i["seconds"] > 61]
    avg_dur = (sum(durs) / len(durs) / 60) if durs else 0
    out = [
        f"제목 평균 {avg_len:.0f}자 · 숫자 포함 {with_num}/{n} · 질문형 {question}/{n} · "
        f"자극어(충격·결국·이유·실화 등) {strong}/{n}",
    ]
    if avg_dur:
        out.append(f"롱폼 평균 길이 {avg_dur:.1f}분 · 쇼츠 {shorts}/{n}")
    else:
        out.append(f"쇼츠 {shorts}/{n}")
    return out


def hook_examples(items: list[dict]) -> list[str]:
    """상위 영상 제목에서 훅 유형을 뽑아 보여 준다."""
    kinds = {
        "손해·경고형": r"모르면|손해|놓치면|위험|경고|사기|주의",
        "숫자·금액형": r"\d+\s*(만원|원|억|%|개|가지|년)",
        "질문·궁금증형": r"\?|까\?|왜|이유|무엇|어떻게",
        "반전·실화형": r"실화|충격|반전|결국|비밀|몰랐|진짜",
        "비교·순위형": r"vs|비교|순위|TOP|베스트|차이",
    }
    counts = {k: 0 for k in kinds}
    for it in items:
        for k, pat in kinds.items():
            if re.search(pat, it["title"], re.I):
                counts[k] += 1
    ranked = sorted(counts.items(), key=lambda kv: -kv[1])
    return [f"{k} {v}편" for k, v in ranked if v]


# ---------------------------------------------------------------- 출력
def cell(text: str, limit: int = 46) -> str:
    """마크다운 표를 깨뜨리는 문자(| 개행)를 바꿔 준다."""
    t = (text or "").replace("|", "｜").replace("\n", " ")
    return t[:limit]


def fmt_ratio(ratio: float | None) -> str:
    if not ratio:
        return "-"
    return f"{ratio:.2f}배" if ratio < 1 else f"{ratio:.1f}배"


def fmt_row(i: int, v: dict) -> str:
    subs = f"{R.fmt_num(v.get('subs'))}" if v.get("subs") is not None else "미공개"
    ratio = fmt_ratio(v.get("ratio"))
    vph = f"{R.fmt_num(int(v['vph']))}/h" if v.get("vph") else "-"
    dur = v.get("duration") or "-"
    return (f"| {i} | [{cell(v['title'])}]({v['url']}) | {cell(v['channel'], 22)}({subs}) | "
            f"{R.fmt_num(v.get('views'))} | {v.get('published') or '-'} | {ratio} | {vph} | "
            f"{dur} | {v['score']} |")


def render_md(payload: dict, log: R.SourceLog, elapsed: float) -> str:
    now = R.now_kst()
    L: list[str] = []
    L.append(f"# 📡 유튜브 소형 채널 떡상 레이더 — {now:%Y-%m-%d %H:%M} KST")
    L.append("")
    L.append(f"- 실행: {now:%Y-%m-%d %H:%M:%S} (소요 {elapsed:.0f}초)")
    L.append(f"- 수집 영상 **{payload['scanned']}건** → 떡상 후보 **{payload['kept']}건**")
    L.append("- 지표: **구독자 대비 조회수 배수**(views/subs) · **시간당 조회수**(views/hours) · "
             f"소형 채널 기준 구독자 {SMALL_CHANNEL:,}명 이하")
    L.append("- 제외: 내 채널 · 조회수 500 미만 · 업로드 7일 초과 · 구독자 "
             f"{BIG_CHANNEL:,}명 초과(참고 목록으로만)")
    L.append("")

    L.append("## 🚀 분야별 떡상 TOP")
    for cat, cfg in CATEGORIES.items():
        items = payload["by_category"].get(cat, [])
        L.append("")
        L.append(f"### {cfg['emoji']} {cat}  →  내 채널: {cfg['mine']}")
        if not items:
            L.append("")
            L.append("- 이번 주 조건(조회수·업로드)을 넘긴 소형 채널 영상이 없습니다.")
            continue
        L.append("")
        L.append("| # | 제목 | 채널(구독자) | 조회수 | 업로드 | 배수 | 시간당 | 길이 | 점수 |")
        L.append("|---|---|---|---|---|---|---|---|---|")
        for i, v in enumerate(items, 1):
            L.append(fmt_row(i, v))
        L.append("")
        for p in patterns(items):
            L.append(f"- {p}")
        hooks = hook_examples(items)
        if hooks:
            L.append(f"- 상위 제목 훅 유형: {', '.join(hooks)}")
        top = items[0]
        L.append(f"- 벤치마킹 포인트: `{cell(top['channel'], 24)}`의 "
                 f"「{cell(top['title'], 40)}」 — 구독자 {R.fmt_num(top.get('subs'))}명이 "
                 f"조회수 {R.fmt_num(top.get('views'))}회({fmt_ratio(top.get('ratio'))}), "
                 f"업로드 {top.get('published') or '-'}")

    shorts = payload.get("shorts", {})
    if shorts:
        L.append("")
        L.append("## 📱 쇼츠 참고")
        L.append("")
        L.append("| 분야 | 제목 | 채널 | 조회수 | 업로드 | 링크 |")
        L.append("|---|---|---|---|---|---|")
        for cat, rows in shorts.items():
            for s in rows:
                L.append(f"| {cat} | {s['title'][:36]} | {s.get('channel', '미확인')} | "
                         f"{R.fmt_num(s.get('views'))} | {s.get('ago', '-')} | "
                         f"[열기]({s['url']}) |")
        L.append("")
        L.append("- 쇼츠는 검색 결과에 구독자 수가 없어 배수 계산이 안 됩니다. "
                 "제목·소재·조회 속도만 참고하세요.")
        if any(s.get("note") for rows in shorts.values() for s in rows):
            L.append("- 이번 검색 질의의 쇼츠 선반에는 최근 7일 영상이 없어, "
                     "인기 쇼츠(1개)를 참고로만 붙였습니다.")

    ref = payload.get("big_ref", [])
    if ref:
        L.append("")
        L.append("## 🐘 대형 채널 참고 (벤치마킹 대상 아님)")
        for v in ref[:5]:
            L.append(f"- {cell(v['channel'], 24)}({R.fmt_num(v.get('subs'))}) "
                     f"「{cell(v['title'], 40)}」 조회수 {R.fmt_num(v.get('views'))} · "
                     f"배수 {fmt_ratio(v.get('ratio'))}")

    L.append("")
    L.append("## 📶 소스 상태")
    L.append("")
    L.append(log.markdown())
    failed = log.failed()
    if failed:
        L.append("")
        L.append("실패: " + ", ".join(f["source"] for f in failed) + " → 다음 회차 재시도")
    L.append("")
    L.append(f"<!-- generated by work/trend-radar/youtube_radar.py at {now.isoformat()} -->")
    return "\n".join(L)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--quiet", action="store_true")
    args = ap.parse_args()

    t0 = time.time()
    R.ensure_dirs()
    sess = R.session()
    log = R.SourceLog()
    subs_cache = SubsCache(sess)

    scanned = 0
    pool: list[dict] = []
    shorts_pool: dict[str, list[dict]] = {}

    for cat, cfg in CATEGORIES.items():
        start = time.time()
        got: list[dict] = []
        fails = 0
        for q in cfg["queries"]:
            payload = yt_search(sess, q, SP_WEEK_VIEWS)
            if not payload:
                fails += 1
                continue
            got.extend(videos_from(payload))
            R.polite_sleep(0.6, 1.2)
        scanned += len(got)
        for v in got:
            v["category"] = cat
        pool.extend({k: v[k] for k in v} for v in got)
        log.add(f"유튜브 검색 · {cat}", fails < len(cfg["queries"]),
                f"{len(got)}건(질의 {len(cfg['queries'])}개, 실패 {fails})",
                len(got), time.time() - start)

        # 쇼츠 선반
        start = time.time()
        sp = yt_search(sess, cfg["queries"][0], SP_SHORTS)
        R.polite_sleep(0.5, 0.9)
        rows = shorts_from(sp) if sp else []
        recent = [s for s in rows
                  if s.get("hours") is not None and s["hours"] <= 168
                  and (s.get("views") or 0) >= 1000]
        recent.sort(key=lambda s: -(s.get("views") or 0))
        if recent:
            for s in recent:
                s["note"] = ""
            shorts_pool[cat] = recent[:TOP_SHORTS + 2]
        else:
            old = [s for s in rows if (s.get("views") or 0) >= 10000]
            old.sort(key=lambda s: -(s.get("views") or 0))
            for s in old:
                s["note"] = "최근 7일 내 없음 → 인기 쇼츠 참고"
            shorts_pool[cat] = old[:1]
        log.add(f"쇼츠 · {cat}", sp is not None,
                f"쇼츠 {len(rows)}건 중 최근7일 {len(recent)}건", len(recent),
                time.time() - start)

    # 중복 제거 + 1차 필터
    uniq: dict[str, dict] = {}
    for v in pool:
        if v["video_id"] in uniq:
            uniq[v["video_id"]]["category"] = v["category"]
            continue
        uniq[v["video_id"]] = v
    cand = []
    for v in uniq.values():
        if v.get("channel_id") in OWN_CHANNELS:
            continue
        if (v.get("views") or 0) < 500:
            continue
        if v.get("hours") is None or v["hours"] > 168:
            continue
        cand.append(v)

    # 구독자 수 조회(고유 채널, 조회수 높은 순으로)
    cand.sort(key=lambda v: -(v.get("views") or 0))
    seen: set[str] = set()
    for v in cand:
        cid = v.get("channel_id")
        if not cid or cid in seen:
            v["subs"] = subs_cache.cache.get(cid, {}).get("subs") if cid else None
            v["subs_kind"] = subs_cache.cache.get(cid, {}).get("kind", "")
            continue
        seen.add(cid)
        subs, kind = subs_cache.get(cid, v.get("channel", ""))
        v["subs"] = subs
        v["subs_kind"] = kind
    log.add("구독자 수 조회", True, f"호출 {subs_cache.calls}회 · 고유 채널 {len(seen)}개",
            len(seen))
    subs_cache.save()

    for v in cand:
        score_video(v)

    by_cat: dict[str, list[dict]] = {}
    big_ref: list[dict] = []
    for cat in CATEGORIES:
        rows = [v for v in cand if v["category"] == cat]
        ref = [v for v in rows if v["tier"] == "대형(참고)"]
        big_ref.extend(ref[:2])
        small = [v for v in rows if v["tier"] != "대형(참고)"]
        order = {"소형": 0, "구독자 미공개": 1, "중형": 2}
        small.sort(key=lambda v: (order.get(v["tier"], 3), -v["score"]))
        by_cat[cat] = small[:TOP_PER_CATEGORY]

    # 쇼츠 채널 보완(상위 2개씩)
    shorts_out: dict[str, list[dict]] = {}
    for cat, rows in shorts_pool.items():
        if not rows:
            continue
        picked = rows[:TOP_SHORTS]
        for s in picked:
            enrich_short(sess, s, subs_cache)
            R.polite_sleep(0.3, 0.6)
        for s in picked:
            s["ago"] = s.get("published") or _ago(s.get("hours"))
        shorts_out[cat] = picked
    subs_cache.save()

    kept = sum(len(v) for v in by_cat.values())
    payload = {"scanned": scanned, "kept": kept, "by_category": by_cat,
               "shorts": shorts_out, "big_ref": big_ref}
    elapsed = time.time() - t0

    out = {
        "generated_at": R.now_kst().isoformat(),
        "elapsed_seconds": round(elapsed, 1),
        "criteria": {"small_channel_max_subs": SMALL_CHANNEL,
                     "big_channel_max_subs": BIG_CHANNEL,
                     "max_age_hours": 168, "min_views": 500},
        "categories": {
            cat: [{
                "title": v["title"], "url": v["url"], "channel": v["channel"],
                "subscriber": v.get("subs"), "views": v.get("views"),
                "published": v.get("published"), "hours_ago": v.get("hours"),
                "duration": v.get("duration"),
                "views_per_sub": v.get("ratio"), "views_per_hour": v.get("vph"),
                "score": v["score"], "tier": v.get("tier"),
                "category": cat,
            } for v in rows]
            for cat, rows in by_cat.items()
        },
        "shorts": {cat: rows for cat, rows in shorts_out.items()},
        "sources": log.rows,
    }
    (R.OUTPUT_DIR / "radar-youtube.json").write_text(
        json.dumps(out, ensure_ascii=False, indent=1), encoding="utf-8")
    (R.OUTPUT_DIR / "radar-youtube.md").write_text(render_md(payload, log, elapsed),
                                                   encoding="utf-8")

    print(f"[youtube_radar] 완료 {elapsed:.0f}초 · 수집 {scanned}건 · "
          f"후보 {kept}건 · 구독자조회 {subs_cache.calls}회")
    for cat, rows in by_cat.items():
        if rows:
            v = rows[0]
            print(f"  - {cat}: {v['channel']}({R.fmt_num(v.get('subs'))}) "
                  f"「{v['title'][:40]}」 {v['ratio']}배 / {R.fmt_num(int(v['vph'] or 0))}/h")
        else:
            print(f"  - {cat}: 후보 없음")
    print(f"  → {R.OUTPUT_DIR / 'radar-youtube.md'}")
    return 0


def _ago(hours: float | None) -> str:
    if hours is None:
        return "-"
    if hours < 24:
        return f"{hours:.0f}시간 전"
    return f"{hours / 24:.0f}일 전"


if __name__ == "__main__":
    raise SystemExit(main())
