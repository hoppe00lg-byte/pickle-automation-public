#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""qingdao_flight_watch.py — 부산·대구 ↔ 칭다오 2박 3일 왕복 최저가 감시 (GitHub Actions 무료 실행용).

가격 출처는 Travelpayouts(Aviasales) Data API입니다. 서버용 API라 데이터센터 IP에서도 막히지 않고,
무료 티어로 하루 몇십 회 조회에 충분합니다. (트립닷컴 웹은 로그인·봇 차단 때문에 CI에서 쓸 수 없습니다.)

  export TRAVELPAYOUTS_TOKEN=...          # app.travelpayouts.com → 프로필 → API 토큰
  python3 scripts/qingdao_flight_watch.py                     # 감시 + 기록
  python3 scripts/qingdao_flight_watch.py --notify            # 기준 통과 시 알림
  python3 scripts/qingdao_flight_watch.py --fixture test.json # 네트워크 없이 로직 점검
  python3 scripts/qingdao_flight_watch.py --last-depart 2026-12-21 --threshold 200000 --drop 10000

알림 기준(기본값, action.md와 동일)
  · 왕복 총액 200,000원 이하
  · 또는 직전 최저가보다 10,000원 이상 내려간 일정
그 밖에는 기록만 남기고 조용히 끝냅니다. 예매·결제는 절대 하지 않습니다.

상태: state/flight-watch.json   결과: reports/flight-watch/latest.json · latest.md
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import urllib.parse
import urllib.request
from datetime import date, datetime, timedelta, timezone

KST = timezone(timedelta(hours=9))
ROOT = os.path.abspath(os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
STATE_PATH = os.path.join(ROOT, "state", "flight-watch.json")
REPORT_DIR = os.path.join(ROOT, "reports", "flight-watch")
API = "https://api.travelpayouts.com/v1/prices/{kind}"
UA = "pickle-automation-flight-watch/1.0"

ORIGINS = [("PUS", "부산"), ("TAE", "대구")]
DEST = "TAO"
NIGHTS = 2                       # 2박 3일


def kst_now() -> datetime:
    return datetime.now(KST)


def month_list(start: date, end: date) -> list[str]:
    out = []
    y, m = start.year, start.month
    while (y, m) <= (end.year, end.month):
        out.append(f"{y:04d}-{m:02d}")
        m += 1
        if m > 12:
            y, m = y + 1, 1
    return out


def api_get(kind: str, params: dict, token: str, timeout: int = 30) -> dict:
    q = dict(params)
    q["token"] = token
    url = API.format(kind=kind) + "?" + urllib.parse.urlencode(q)
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        body = resp.read().decode("utf-8", "replace")
    data = json.loads(body)
    if not data.get("success", True):
        raise ValueError(f"API 오류: {data}")
    return data


def _parse_dt(value: str | None) -> date | None:
    if not value:
        return None
    try:
        return datetime.fromisoformat(str(value).replace("Z", "+00:00")).date()
    except ValueError:
        try:
            return date.fromisoformat(str(value)[:10])
        except ValueError:
            return None


def walk_offers(node, out: list, origin: str) -> None:
    """응답 구조(cheap/calendar)가 조금 달라도 price가 있는 항목을 모두 모읍니다."""
    if isinstance(node, dict):
        if "price" in node and isinstance(node["price"], (int, float)):
            out.append({
                "origin": origin,
                "price": int(round(float(node["price"]))),
                "depart": _parse_dt(node.get("departure_at") or node.get("depart_date") or node.get("date")),
                "return": _parse_dt(node.get("return_at")),
                "airline": node.get("airline") or "",
                "flight": node.get("flight_number") or "",
                "transfers": node.get("transfers"),
                "foundAt": node.get("found_at") or node.get("expires_at") or "",
            })
        for value in node.values():
            walk_offers(value, out, origin)
    elif isinstance(node, list):
        for value in node:
            walk_offers(value, out, origin)


def pick_best(offers: list, last_depart: date, nights: int) -> tuple[list, list]:
    """2박 3일 조건에 맞는 후보만 남기고 (최저 후보들, 탈락 사유 요약)을 돌려줍니다."""
    today = kst_now().date()
    ok, seen = [], set()
    for o in offers:
        dep = o.get("depart")
        if dep is None:
            continue
        ret = o.get("return") or (dep + timedelta(days=nights))
        if (ret - dep).days != nights:
            continue
        if dep <= today or dep > last_depart:
            continue
        key = (o["origin"], dep, ret, o["price"])
        if key in seen:
            continue
        seen.add(key)
        o["return"] = ret
        o["nights"] = nights
        ok.append(o)
    ok.sort(key=lambda x: x["price"])
    return ok, []


def load_state(path: str) -> dict:
    if not os.path.exists(path):
        return {}
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f) or {}
    except Exception:                                       # noqa: BLE001
        return {}


def save_json(path: str, doc: dict) -> None:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = f"{path}.tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(doc, f, ensure_ascii=False, indent=2, default=str)
        f.write("\n")
    os.replace(tmp, path)


def fetch_offers(token: str, last_depart: date, currency: str, months_back: int) -> tuple[list, list]:
    offers, errors = [], []
    months = month_list(kst_now().date(), last_depart + timedelta(days=31))[:months_back]
    for origin, _name in ORIGINS:
        for month in months:
            for kind in ("cheap", "calendar"):
                try:
                    data = api_get(kind, {"origin": origin, "destination": DEST,
                                          "depart_date": month, "currency": currency,
                                          "calendar_type": "departure_date"}, token)
                    walk_offers(data.get("data"), offers, origin)
                except Exception as exc:                    # noqa: BLE001
                    errors.append(f"{origin} {month} {kind}: {exc}")
    return offers, errors


def main() -> int:
    global ORIGINS, DEST
    ap = argparse.ArgumentParser(description="칭다오 2박 3일 왕복 최저가 감시")
    ap.add_argument("--origin", action="append", default=[], help="출발지 IATA(기본 PUS·TAE)")
    ap.add_argument("--destination", default=DEST)
    ap.add_argument("--last-depart", default="2026-12-21", help="이 날짜까지만 출발(기본 2026-12-21)")
    ap.add_argument("--currency", default="KRW")
    ap.add_argument("--threshold", type=int, default=200000, help="이 금액 이하면 알림")
    ap.add_argument("--drop", type=int, default=10000, help="직전 최저가보다 이만큼 내려가면 알림")
    ap.add_argument("--months", type=int, default=4, help="앞으로 몇 달치를 조회할지")
    ap.add_argument("--state", default=STATE_PATH)
    ap.add_argument("--fixture", default="", help="API 대신 읽을 JSON 파일(로직 점검용)")
    ap.add_argument("--notify", action="store_true")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args()

    if args.origin:
        ORIGINS = [(o.upper(), o.upper()) for o in args.origin]
    DEST = args.destination.upper()
    last_depart = date.fromisoformat(args.last_depart)

    errors: list[str] = []
    if args.fixture:
        with open(args.fixture, encoding="utf-8") as f:
            fixture = json.load(f)
        offers = []
        for origin, _name in ORIGINS:
            walk_offers(fixture.get(origin) or fixture, offers, origin)
    else:
        token = os.environ.get("TRAVELPAYOUTS_TOKEN", "").strip()
        if not token:
            print("[flight-watch] TRAVELPAYOUTS_TOKEN 이 없습니다. "
                  "app.travelpayouts.com → 프로필 → API 에서 무료 토큰을 발급해 Secrets에 넣어 주세요.",
                  file=sys.stderr)
            return 2
        offers, errors = fetch_offers(token, last_depart, args.currency, args.months)

    best: dict[str, dict] = {}
    for origin, name in ORIGINS:
        mine = [o for o in offers if o["origin"] == origin]
        ok, _ = pick_best(mine, last_depart, NIGHTS)
        if ok:
            top = ok[:3]
            best[origin] = {"name": name, "best": top[0], "top": top,
                            "count": sum(1 for o in mine if o.get("depart"))}

    state = load_state(os.path.expanduser(args.state))
    prev = (state.get("best") or {})
    alerts: list[dict] = []
    for origin, rec in best.items():
        price = rec["best"]["price"]
        old = ((prev.get(origin) or {}).get("best") or {}).get("price")
        reason = ""
        if price <= args.threshold:
            reason = f"{args.threshold:,}원 이하"
        elif isinstance(old, int) and old - price >= args.drop:
            reason = f"직전 {old:,}원 → {args.drop:,}원 이상 하락"
        if reason:
            alerts.append({"origin": origin, "reason": reason, "price": price,
                           "prevPrice": old, "offer": rec["best"]})

    now = kst_now()
    report = {
        "checkedAt": now.isoformat(timespec="seconds"),
        "route": {"origins": [o for o, _ in ORIGINS], "destination": DEST, "nights": NIGHTS,
                  "lastDepart": args.last_depart, "currency": args.currency},
        "rules": {"threshold": args.threshold, "drop": args.drop},
        "best": best, "alerts": alerts, "errors": errors[:20],
        "offersSeen": len(offers),
    }

    if not args.dry_run:
        save_json(os.path.join(REPORT_DIR, "latest.json"), report)
        lines = [f"# 칭다오 2박 3일 최저가 ({now:%Y-%m-%d %H:%M} KST)", ""]
        if not best:
            lines.append("조회된 2박 3일 일정이 없습니다(가격 소스 응답 없음 또는 기간 밖).")
        for origin, rec in best.items():
            b = rec["best"]
            lines.append(f"- **{rec['name']}({origin})** 최저 {b['price']:,}원 · "
                         f"{b['depart']}~{b['return']} · {b['airline']}{b['flight'] or ''}")
            for t in rec["top"][1:]:
                lines.append(f"  - {t['depart']}~{t['return']} {t['price']:,}원")
        if alerts:
            lines += ["", "## 알림 조건 통과"] + [f"- {a['origin']} {a['price']:,}원 ({a['reason']})" for a in alerts]
        if errors:
            lines += ["", "## 조회 실패", *[f"- {e}" for e in errors[:10]]]
        with open(os.path.join(REPORT_DIR, "latest.md"), "w", encoding="utf-8") as f:
            f.write("\n".join(lines) + "\n")

        state["best"] = {o: {"name": r["name"], "best": {k: (str(v) if isinstance(v, date) else v)
                                                         for k, v in r["best"].items()}}
                         for o, r in best.items()} or prev
        state["lastRun"] = report["checkedAt"]
        history = (state.get("history") or [])[:90]
        history.insert(0, {"at": report["checkedAt"],
                           "prices": {o: r["best"]["price"] for o, r in best.items()}})
        state["history"] = history[:90]
        save_json(os.path.expanduser(args.state), state)

    for origin, rec in best.items():
        b = rec["best"]
        print(f"[flight-watch] {rec['name']}({origin}) 최저 {b['price']:,}원 "
              f"{b['depart']}~{b['return']} ({rec['count']}건 조회)")
    if not best:
        print("[flight-watch] 2박 3일 후보 없음")
    if alerts:
        print(f"[flight-watch] 알림 조건 {len(alerts)}건")
        if args.notify:
            sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
            import notify                                        # noqa: E402
            lines = []
            for a in alerts:
                o = a["offer"]
                lines.append(f"· {o['origin']}→{DEST} {o['depart']}~{o['return']} "
                             f"{a['price']:,}원 ({a['reason']})")
                lines.append(f"  {o['airline']}{o['flight'] or ''}")
            lines.append("예매는 하지 않았습니다. 진행할지 알려 주세요.")
            print(f"[flight-watch] 알림: {notify.send('칭다오 항공권', '최저가 조건 통과', lines)}")
    if args.json:
        print(json.dumps({"best": {o: r["best"]["price"] for o, r in best.items()},
                          "alerts": alerts, "errors": errors[:5]},
                         ensure_ascii=False, default=str))
    if errors and not best:
        return 3
    return 0


if __name__ == "__main__":
    sys.exit(main())
