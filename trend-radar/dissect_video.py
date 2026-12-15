#!/usr/bin/env python3
"""1위 떡상 영상 해부용 메타 수집기.

유튜브 시청 페이지 HTML(ytInitialData)과 innertube next(댓글)를 읽어
제목·설명·조회수·게시일·상위 댓글(고정 여부)·썸네일을 JSON으로 남긴다.
API 키·로그인 불필요. (플레이어 응답은 봇 차단이라 쓰지 않는다.)

사용: python3 work/trend-radar/dissect_video.py <videoId> [...]
"""
from __future__ import annotations

import json
import re
import sys
import urllib.parse
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import radar_lib as R                                    # noqa: E402

KEY = "AIzaSyAO_FJ2SlqU8Q4STEHLGCilw_Y9_11qcW8"
CLIENT = {"clientName": "WEB", "clientVersion": "2.20241126.01.00",
          "hl": "ko", "gl": "KR"}
OUT = R.OUTPUT_DIR / "dissect"


def find_all(obj, key, out):
    if isinstance(obj, dict):
        if key in obj:
            out.append(obj[key])
        for v in obj.values():
            find_all(v, key, out)
    elif isinstance(obj, list):
        for v in obj:
            find_all(v, key, out)
    return out


def txt(node) -> str:
    if isinstance(node, dict):
        if "simpleText" in node:
            return node["simpleText"]
        if "runs" in node:
            return "".join(r.get("text", "") for r in node["runs"])
        if "content" in node:
            return node["content"]
    return node if isinstance(node, str) else ""


def grab(html, name):
    i = html.find(name + " = ")
    if i < 0:
        return None
    i += len(name) + 3
    try:
        obj, _ = json.JSONDecoder().raw_decode(html[i:])
        return obj
    except Exception:                                     # noqa: BLE001
        return None


def comments(sess, data, limit=12):
    tok = None
    for e in data.get("engagementPanels", []):
        ep = e.get("engagementPanelSectionListRenderer", {})
        if ep.get("panelIdentifier") == "engagement-panel-comments-section":
            toks = find_all(ep, "continuationCommand", [])
            if toks:
                tok = toks[0]["token"]
            count = txt(ep.get("header", {}).get("engagementPanelTitleHeaderRenderer", {})
                        .get("contextualInfo", {}))
    if not tok:
        return [], count if 'count' in dir() else ""
    body = {"context": {"client": CLIENT}, "continuation": tok}
    p = R.http_post_json(sess, f"https://www.youtube.com/youtubei/v1/next?key={KEY}&prettyPrint=false",
                         body, timeout=30, retries=1)
    if not p:
        return [], ""
    out = []
    for c in find_all(p, "commentEntityPayload", [])[:limit]:
        pr = c.get("properties", {})
        out.append({
            "author": (c.get("author", {}) or {}).get("displayName") or pr.get("authorButtonA11y", ""),
            "text": (pr.get("content", {}) or {}).get("content", ""),
            "pinned": pr.get("pinnedText") or "",
            "likes": (c.get("toolbar", {}) or {}).get("likeCountNotliked", ""),
            "replies": (c.get("toolbar", {}) or {}).get("replyCount", ""),
            "published": pr.get("publishedTime", ""),
        })
    return out, count if 'count' in dir() else ""


def dissect(sess, vid: str) -> dict:
    html = R.http_get(sess, f"https://www.youtube.com/watch?v={vid}").text
    d = grab(html, "ytInitialData") or {}
    title = ""
    views = published = ""
    for pri in find_all(d, "videoPrimaryInfoRenderer", []):
        title = txt(pri.get("title", {})) or title
        views = txt(pri.get("viewCount", {}).get("videoViewCountRenderer", {}).get("viewCount", {})) or views
        published = txt(pri.get("dateText", {})) or published
    owner = ""
    subs = ""
    for sri in find_all(d, "videoSecondaryInfoRenderer", []):
        own = sri.get("owner", {}).get("videoOwnerRenderer", {})
        owner = txt(own.get("title", {})) or owner
        subs = txt(own.get("subscriberCountText", {})) or subs
    desc = ""
    ad = find_all(d, "attributedDescription", [])
    if ad:
        desc = ad[0].get("content", "")
    cs, ccount = comments(sess, d)
    # 썸네일
    OUT.mkdir(parents=True, exist_ok=True)
    thumb = ""
    for name in ("maxresdefault", "sddefault", "hqdefault"):
        url = f"https://i.ytimg.com/vi/{vid}/{name}.jpg"
        r = sess.get(url, timeout=25)
        if r.status_code == 200 and len(r.content) > 5000:
            p = OUT / f"{vid}_{name}.jpg"
            p.write_bytes(r.content)
            thumb = str(p.relative_to(R.ROOT))
            break
    R.polite_sleep(0.5, 1.0)
    return {"video_id": vid, "url": f"https://www.youtube.com/watch?v={vid}",
            "title": title, "channel": owner, "subs_text": subs,
            "views": views, "published": published,
            "description": desc, "comment_count": ccount,
            "comments": cs, "thumbnail": thumb}


def main() -> int:
    vids = sys.argv[1:]
    sess = R.session()
    out = []
    for vid in vids:
        info = dissect(sess, vid)
        info["video_id"] = vid
        out.append(info)
        print(f"[{vid}] {info['title'][:40]} | {info['views']} | 댓글 {info['comment_count']}"
              f" | 고정 {sum(1 for c in info['comments'] if c['pinned'])}")
        print("   desc:", repr(info['description'][:200]))
        for c in info["comments"][:3]:
            print("   -", c["author"], "| pinned:", c["pinned"], "|", repr(c["text"][:120]))
    OUT.mkdir(parents=True, exist_ok=True)
    (OUT / "today.json").write_text(json.dumps(out, ensure_ascii=False, indent=1),
                                    encoding="utf-8")
    print("saved", OUT / "today.json")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
