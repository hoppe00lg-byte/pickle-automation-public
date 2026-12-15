#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""youtube_watch.py — 유튜브 채널 새 영상 감시 (GitHub Actions 무료 실행용).

공개 RSS(`https://www.youtube.com/feeds/videos.xml?channel_id=...`)만 읽습니다.
API 키·로그인·브라우저가 필요 없고, 조회 한 번에 수 초면 끝납니다.

  python3 scripts/youtube_watch.py                     # 등록된 채널 전부 확인
  python3 scripts/youtube_watch.py --notify            # 새 영상이 있으면 알림까지
  python3 scripts/youtube_watch.py --dry-run           # 상태를 저장하지 않고 결과만
  python3 scripts/youtube_watch.py --channel UC-ZoUZVfIsrlfd_Gaq5DBTg

상태 파일: state/youtube-watch.json
  {"channels": {"<channelId>": {"name": "...", "seen_ids": [...], "last_checked": "..."}},
   "pending": {"observed_at": "...", "videos": [{...}]}}

새 영상이 있으면 pending에 쌓고 알림을 보냅니다. pending은 다음 실행이 읽고 비웁니다
(--ack 로 직접 비울 수도 있습니다). 영상 내용 해석(관련성 판단·자막 요약)은 이 스크립트가
하지 않습니다 — 알림에 제목·링크만 담고, 판단이 필요한 회차만 피클이 이어받습니다.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import urllib.request
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta, timezone

KST = timezone(timedelta(hours=9))
ROOT = os.path.abspath(os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
STATE_PATH = os.path.join(ROOT, "state", "youtube-watch.json")
REPORT_DIR = os.path.join(ROOT, "reports", "youtube-watch")
FEED = "https://www.youtube.com/feeds/videos.xml?channel_id={cid}"
NS = {"atom": "http://www.w3.org/2005/Atom", "yt": "http://www.youtube.com/xml/schemas/2015"}
UA = "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) watch/1.0"

# 기본 감시 채널 — 새 채널은 --channel 로 한 번 돌리면 상태에 등록됩니다.
DEFAULT_CHANNELS = [
    {"id": "UC-ZoUZVfIsrlfd_Gaq5DBTg", "name": "디지털노마드"},
]
SEEN_KEEP = 200


def load_state(path: str) -> dict:
    if not os.path.exists(path):
        return {"channels": {}, "pending": None}
    with open(path, encoding="utf-8") as f:
        state = json.load(f)
    if not isinstance(state, dict):
        state = {}
    state.setdefault("channels", {})
    state.setdefault("pending", None)
    return state


def save_state(path: str, state: dict) -> None:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = f"{path}.tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(state, f, ensure_ascii=False, indent=2)
        f.write("\n")
    os.replace(tmp, path)


def fetch_feed(cid: str, timeout: int = 20) -> tuple[str, list[dict]]:
    req = urllib.request.Request(FEED.format(cid=cid), headers={
        "Accept": "application/atom+xml,application/xml,text/xml",
        "Accept-Encoding": "identity",
        "User-Agent": UA,
    })
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        if resp.headers.get("Content-Encoding", "identity") != "identity":
            raise ValueError("unsupported response encoding")
        raw = resp.read(2 * 1024 * 1024 + 1)
    if len(raw) > 2 * 1024 * 1024:
        raise ValueError("response too large")
    root = ET.fromstring(raw)
    ch_el = root.find("yt:channelId", NS)
    title_el = root.find("atom:title", NS)
    got = (ch_el.text or "").strip() if ch_el is not None else ""
    if got not in (cid, cid[2:]):
        raise ValueError(f"channelId mismatch ({got or 'none'})")
    channel_title = (title_el.text or "").strip() if title_el is not None else ""
    videos = []
    for entry in root.findall("atom:entry", NS):
        vid = entry.find("yt:videoId", NS)
        if vid is None or not (vid.text or "").strip():
            continue
        t = entry.find("atom:title", NS)
        p = entry.find("atom:published", NS)
        link = entry.find("atom:link", NS)
        v = (vid.text or "").strip()
        videos.append({
            "video_id": v,
            "title": (t.text or "").strip() if t is not None else "",
            "published": (p.text or "").strip() if p is not None else "",
            "url": (link.attrib.get("href") if link is not None else "") or f"https://www.youtube.com/watch?v={v}",
        })
    return channel_title, videos


def main() -> int:
    ap = argparse.ArgumentParser(description="유튜브 채널 새 영상 감시")
    ap.add_argument("--channel", action="append", default=[], help="채널 ID(여러 번 지정 가능)")
    ap.add_argument("--name", default="", help="--channel 로 새로 등록할 때 표시 이름")
    ap.add_argument("--state", default=STATE_PATH)
    ap.add_argument("--notify", action="store_true", help="새 영상이 있으면 알림 전송")
    ap.add_argument("--dry-run", action="store_true", help="상태 파일을 쓰지 않음")
    ap.add_argument("--ack", action="store_true", help="pending을 비우고 종료")
    ap.add_argument("--since-hours", type=float, default=0,
                    help="이 시간 안에 올라온 영상만 새 것으로 봅니다(0=제한 없음)")
    ap.add_argument("--json", action="store_true", help="결과를 JSON으로 출력")
    args = ap.parse_args()

    state = load_state(os.path.expanduser(args.state))
    if args.ack:
        state["pending"] = None
        if not args.dry_run:
            save_state(args.state, state)
        print("[youtube-watch] pending을 비웠습니다.")
        return 0

    channels = [{"id": c["id"], "name": c.get("name", "")} for c in DEFAULT_CHANNELS]
    for cid in args.channel:
        channels.append({"id": cid.strip(), "name": args.name})

    cutoff = None
    if args.since_hours > 0:
        cutoff = datetime.now(timezone.utc) - timedelta(hours=args.since_hours)

    new_videos: list[dict] = []
    failed: list[dict] = []
    for ch in channels:
        cid = ch["id"]
        rec = state["channels"].setdefault(cid, {"name": ch.get("name", ""), "seen_ids": []})
        if ch.get("name"):
            rec["name"] = ch["name"]
        try:
            channel_title, videos = fetch_feed(cid)
        except Exception as exc:                            # noqa: BLE001
            failed.append({"channel_id": cid, "error": str(exc)})
            print(f"[youtube-watch] {cid} 피드 실패: {exc}", file=sys.stderr)
            continue
        if channel_title and not rec.get("name"):
            rec["name"] = channel_title
        seen = set(rec.get("seen_ids") or [])
        if not seen:
            # 첫 실행: 지금 올라와 있는 영상을 모두 '새 영상'으로 알리지 않도록 기준선으로 삼습니다.
            rec["seen_ids"] = [v["video_id"] for v in videos][:SEEN_KEEP]
            rec["last_checked"] = datetime.now(KST).isoformat(timespec="seconds")
            rec["baseline_at"] = rec["last_checked"]
            print(f"[youtube-watch] {rec.get('name') or cid}: 첫 실행 — 기준선 {len(videos)}건 등록")
            continue
        fresh = []
        for v in videos:
            if v["video_id"] in seen:
                continue
            if cutoff is not None:
                try:
                    pub = datetime.fromisoformat(v["published"].replace("Z", "+00:00"))
                except ValueError:
                    pub = None
                if pub is not None and pub < cutoff:
                    continue
            fresh.append(v)
        if not fresh and not seen:
            continue
        if fresh:
            for v in fresh:
                v["channel_id"] = cid
                v["channel_name"] = rec.get("name", "")
            new_videos.extend(fresh)
        rec["seen_ids"] = list(dict.fromkeys(list(seen) + [v["video_id"] for v in fresh] + [v["video_id"] for v in videos]))[:SEEN_KEEP]
        rec["last_checked"] = datetime.now(KST).isoformat(timespec="seconds")
        print(f"[youtube-watch] {rec.get('name') or cid}: 새 영상 {len(fresh)}건 / 피드 {len(videos)}건")

    if new_videos:
        state["pending"] = {
            "observed_at": datetime.now(KST).isoformat(timespec="seconds"),
            "videos": new_videos,
        }

    os.makedirs(REPORT_DIR, exist_ok=True)
    report = {
        "checkedAt": datetime.now(KST).isoformat(timespec="seconds"),
        "newCount": len(new_videos),
        "newVideos": new_videos,
        "failed": failed,
        "channels": {c: {"name": r.get("name", ""), "lastChecked": r.get("last_checked", "")}
                     for c, r in state["channels"].items()},
    }
    latest = os.path.join(REPORT_DIR, "latest.json")
    recent = os.path.join(REPORT_DIR, "recent.json")
    history = []
    if os.path.exists(recent):
        try:
            with open(recent, encoding="utf-8") as f:
                history = (json.load(f) or {}).get("items") or []
        except Exception:                                   # noqa: BLE001
            history = []
    entry = {
        "checkedAt": report["checkedAt"],
        "newCount": len(new_videos),
        "videos": [{k: v[k] for k in ("video_id", "title", "url", "published")}
                   | {"channel_name": v.get("channel_name", "")} for v in new_videos],
    }
    history = ([entry] if new_videos else []) + history
    history = history[:60]

    if not args.dry_run:
        save_state(args.state, state)
        with open(latest, "w", encoding="utf-8") as f:
            json.dump(report, f, ensure_ascii=False, indent=2)
            f.write("\n")
        with open(recent, "w", encoding="utf-8") as f:
            json.dump({"version": 1, "items": history}, f, ensure_ascii=False, indent=2)
            f.write("\n")

    if new_videos and args.notify:
        sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
        import notify                                            # noqa: E402
        lines = []
        for v in new_videos[:8]:
            lines.append(f"· {v.get('channel_name') or v['channel_id']}: {v['title']}")
            lines.append(f"  {v['url']}  ({v['published'][:10]})")
        if len(new_videos) > 8:
            lines.append(f"… 외 {len(new_videos) - 8}건")
        sent = notify.send("유튜브 새 영상", f"{len(new_videos)}건 새 영상", lines)
        print(f"[youtube-watch] 알림: {sent}")

    if args.json:
        print(json.dumps({"ok": not failed or bool(new_videos), "new": len(new_videos),
                          "failed": failed, "videos": new_videos}, ensure_ascii=False))
    if failed and not new_videos:
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
