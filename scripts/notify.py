#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""notify.py — 감시 스크립트가 찾은 새 소식을 한 곳으로 보냅니다.

GitHub Actions에서는 값이 있는 알림 수단 하나를 골라 씁니다(우선순위 순).

  1) 텔레그램   secrets.TELEGRAM_BOT_TOKEN + secrets.TELEGRAM_CHAT_ID
  2) GitHub 이슈  GH_ISSUE_REPO(예: hoppe00lg-byte/pickle-automation) + GH_TOKEN
                  → 저장소 watch 설정에 따라 GitHub 알림 메일이 갑니다.
  3) 파일       reports/notices/YYYY-MM-DD.md 에 덧붙입니다(항상 남깁니다).

값이 하나도 없으면 조용히 3)만 하고 False를 돌려줍니다. 실패해도 예외를 올리지 않고
(알림 하나 때문에 감시 자체를 실패시키지 않습니다) 결과만 False로 알립니다.
"""
from __future__ import annotations

import json
import os
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone

KST = timezone(timedelta(hours=9))
ROOT = os.path.abspath(os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
UA = "pickle-automation-watch/1.0"


def kst_now() -> datetime:
    return datetime.now(KST)


def _post_json(url: str, payload: dict, timeout: int = 20) -> dict:
    data = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(url, data=data, method="POST",
                                 headers={"Content-Type": "application/json", "User-Agent": UA})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8") or "{}")


def _telegram(text: str) -> bool:
    token = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()
    chat = os.environ.get("TELEGRAM_CHAT_ID", "").strip()
    if not token or not chat:
        return False
    try:
        _post_json(f"https://api.telegram.org/bot{token}/sendMessage",
                   {"chat_id": chat, "text": text[:3900], "disable_web_page_preview": True})
        return True
    except Exception as exc:                                # noqa: BLE001
        print(f"[notify] 텔레그램 전송 실패: {exc}")
        return False


def _github_issue(text: str, title: str) -> bool:
    repo = os.environ.get("GH_ISSUE_REPO", "").strip()
    token = (os.environ.get("GH_TOKEN") or os.environ.get("GITHUB_TOKEN") or "").strip()
    if not repo or not token:
        return False
    try:
        req = urllib.request.Request(
            f"https://api.github.com/repos/{repo}/issues",
            data=json.dumps({"title": title[:250], "body": text}).encode("utf-8"),
            method="POST",
            headers={"Authorization": f"Bearer {token}", "Accept": "application/vnd.github+json",
                     "Content-Type": "application/json", "User-Agent": UA},
        )
        with urllib.request.urlopen(req, timeout=25) as resp:
            resp.read()
        return True
    except Exception as exc:                                # noqa: BLE001
        print(f"[notify] 이슈 생성 실패: {exc}")
        return False


def _file(text: str, name: str) -> str:
    d = os.path.join(ROOT, "reports", "notices")
    os.makedirs(d, exist_ok=True)
    path = os.path.join(d, f"{kst_now():%Y-%m-%d}.md")
    exists = os.path.exists(path)
    with open(path, "a", encoding="utf-8") as f:
        if not exists:
            f.write(f"# 알림 기록 {kst_now():%Y-%m-%d}\n\n")
        f.write(f"## {kst_now():%H:%M} KST · {name}\n\n{text}\n\n")
    return os.path.relpath(path, ROOT)


def send(name: str, title: str, lines: list[str]) -> dict:
    """알림 한 건을 보냅니다. 보낸 수단을 돌려줍니다."""
    text = "\n".join(lines)
    sent = {"telegram": False, "issue": False, "file": ""}
    sent["telegram"] = _telegram(f"[{name}] {title}\n\n{text}")
    if not sent["telegram"]:
        sent["issue"] = _github_issue(f"{text}\n\n---\n{name} · {kst_now():%Y-%m-%d %H:%M} KST",
                                      f"[{name}] {title}")
    sent["file"] = _file(text, name)
    return sent


if __name__ == "__main__":
    import sys
    print(json.dumps(send("테스트", "알림 경로 점검", ["이 줄은 알림 경로 테스트입니다."]),
                     ensure_ascii=False))
    sys.exit(0)
