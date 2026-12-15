#!/usr/bin/env python3
"""
cards_scanner.py — 기념카드(TCG) 국내외 시세·마진 스캐너 · 포켓몬 · 원피스 · 유희왕
================================================================================

'일본 카드샵에서 사서 한국에 팔면, 국제배송·관부가세·플랫폼 수수료를 빼고 얼마가 남는지'를
카드마다 계산한다. 카드는 판본(printing) 단위로 특정한다.

  python3 scripts/cards_scanner.py                 # 오늘 날짜로 전체 카드 스캔
  python3 scripts/cards_scanner.py --game onepiece # 게임 하나만
  python3 scripts/cards_scanner.py --only sv2a-201,TRC1-JP000
  python3 scripts/cards_scanner.py --dry-run

출력 (기존 리셀 스캐너와 같은 폴더 — 워크플로가 이 폴더를 커밋한다)
  reports/resell-margin/cards-YYYY-MM-DD.md
  reports/resell-margin/cards-YYYY-MM-DD.json
  reports/resell-margin/cards-latest.json

원칙
  · 같은 언어판끼리만 비교한다. 일본판 카드의 일본 구매가 ↔ 같은 일본판 카드의 국내 시세.
  · 국내 시세는 '판본 코드'가 정확히 같은 페이지만 쓴다(SV2A201-165 · OP01-001-L-P · TRC1-JP000).
    같은 코드라도 페러럴·프로모·재판이면 값이 몇 배 갈리기 때문이다.
  · 조회에 실패했거나 국내 기준가가 오래된 카드는 지어내지 않고 '제외'로 남긴다.
"""
from __future__ import annotations

import argparse
import glob
import json
import os
import re
import sys
import time
from datetime import datetime, timedelta, timezone

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

import cards_sources as cs        # noqa: E402
import resell_calc as calc         # noqa: E402

REPO_ROOT = os.path.dirname(HERE)
OUT_DIR = os.path.join(REPO_ROOT, "reports", "resell-margin")
CFG_PATH = os.path.join(HERE, "cards_config.json")
# 국내 기준가 이력 — 직전 리포트와 비교해 '단일 매물 허수'를 가려낸다.
# 워크플로가 reports/resell-margin 폴더째 커밋하므로 이 폴더 안에 둔다.
HISTORY_PATH = os.path.join(OUT_DIR, "cards-price-history.json")
HISTORY_KEEP_DAYS = 60
HISTORY_MAX_OBS = 40
KST = timezone(timedelta(hours=9))

CARD_ITEM_TYPE = "card"       # resell_config.json 의 duty_rate_pct·weight_kg_by_type
CARD_CHANNEL = "kream_card"   # resell_config.json 의 sell.channels
MAX_KR_AGE_DAYS = 30

GAME_LABEL = {
    "pokemon": ("포켓몬", "Pokémon"),
    "onepiece": ("원피스", "One Piece"),
    "yugioh": ("유희왕", "Yu-Gi-Oh!"),
}


def load_cfg() -> dict:
    with open(CFG_PATH, "r", encoding="utf-8") as f:
        return json.load(f)


def won(n) -> str:
    if n is None:
        return "—"
    n = int(round(n))
    return ("-" if n < 0 else "") + f"{abs(n):,}원"


def yen(n) -> str:
    if n is None:
        return "—"
    return f"¥{int(round(n)):,}"


def _compute(price_jpy: float, sell_krw: int, origin: str, weight: float, calc_cfg: dict) -> dict:
    return calc.compute(
        price_local=float(price_jpy), currency="JPY", origin=origin,
        item_type=CARD_ITEM_TYPE, weight_kg=weight,
        domestic_price_krw=sell_krw, cfg=calc_cfg, channel=CARD_CHANNEL,
        sell_price_krw=sell_krw,
    )


# ---------------------------------------------------------------------------
# 국내 기준가 이력 · 이상치(허수 매물) 필터
# ---------------------------------------------------------------------------
def _parse_at(value) -> datetime | None:
    try:
        dt = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except (TypeError, ValueError):
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=KST)
    return dt


def load_history() -> dict:
    """카드별 국내 기준가·순마진 관측 이력. 파일이 없거나 깨졌으면 빈 이력으로 시작한다."""
    try:
        with open(HISTORY_PATH, "r", encoding="utf-8") as f:
            h = json.load(f)
        if isinstance(h, dict) and isinstance(h.get("cards"), dict):
            return h
    except (FileNotFoundError, json.JSONDecodeError, OSError):
        pass
    return {"version": 1, "cards": {}}


def seed_history_from_reports(hist: dict, today: datetime) -> int:
    """이력 파일이 비어 있을 때, 지난 날짜의 cards-YYYY-MM-DD.json 리포트에서 기준값을 채운다.
    오늘 날짜 리포트는 이번 실행이 덮어쓰므로 쓰지 않는다(허수 값이 기준값이 되는 것을 막는다)."""
    if hist["cards"]:
        return 0
    added = 0
    for path in sorted(glob.glob(os.path.join(OUT_DIR, "cards-*.json"))):
        name = os.path.basename(path)
        if not re.match(r"^cards-\d{4}-\d{2}-\d{2}\.json$", name):
            continue
        if name[6:16] >= today.strftime("%Y-%m-%d"):
            continue
        try:
            with open(path, "r", encoding="utf-8") as f:
                rep = json.load(f)
        except (OSError, json.JSONDecodeError):
            continue
        at = rep.get("generated_at") or f"{name[6:16]}T00:00:00+09:00"
        for it in rep.get("items") or []:
            try:
                kr = int(it["kr_price_krw"])
                jp = int(round(float(it["jp_price_jpy"])))
                margin = int(round(float(it["net_margin_krw"])))
            except (KeyError, TypeError, ValueError):
                continue
            hist["cards"].setdefault(str(it.get("id")), []).append(
                {"at": at, "jp": jp, "kr": kr, "margin": margin, "spike": False, "src": "report"})
            added += 1
    return added


def history_baseline(hist: dict, card_id: str, now: datetime, cfg: dict) -> dict | None:
    """직전 리포트 기준값(가장 최근 정상 관측)과 그 구간 중앙값."""
    obs = []
    for o in hist["cards"].get(card_id, []):
        if o.get("spike"):
            continue
        at = _parse_at(o.get("at"))
        if not at or at >= now:
            continue
        obs.append({**o, "_at": at})
    if not obs:
        return None
    lookback = float(cfg.get("spike_lookback_days", 28))
    cutoff = now - timedelta(days=lookback)
    obs = [o for o in obs if o["_at"] >= cutoff]
    if not obs:
        return None
    obs.sort(key=lambda o: o["_at"])
    krs = sorted(int(o["kr"]) for o in obs if o.get("kr"))
    return {"prev": obs[-1], "kr_median": krs[len(krs) // 2] if krs else None, "n": len(obs)}


def detect_spike(cfg: dict, jp_price_jpy: float, kr_price_krw: int, margin_krw: float,
                 invested_krw: float, base: dict | None) -> dict | None:
    """직전 리포트(28일 구간) 대비 국내가·순마진이 비정상으로 뛴 항목을 찾는다.
    국내 기준가는 KREAM '판매 등록가(최저)'라 매물 한 건이 비정상 호가로 올라오면
    시세가 통째로 튄 것처럼 보인다. 그런 단일 매물 허수를 순위에서 빼기 위한 안전 필터다."""
    if not base:
        return None
    prev = base["prev"]
    prev_kr = int(prev.get("kr") or 0)
    prev_at = _parse_at(prev.get("at"))
    when = prev_at.strftime("%m-%d %H:%M") if prev_at else "직전"
    pct = float(cfg.get("kr_spike_pct", 100))

    if prev_kr > 0:
        jump = (kr_price_krw / prev_kr - 1) * 100
        if jump >= pct:
            return {
                "kind": "kr_price",
                "baseline_krw": prev_kr,
                "current_krw": int(kr_price_krw),
                "jump_pct": round(jump, 1),
                "baseline_at": prev.get("at"),
                "reason": (f"국내 기준가가 직전 리포트({when} · {won(prev_kr)}) 대비 "
                           f"{jump:+.0f}% 급등 — 단일 매물 허수로 보고 제외"),
            }

    # 일본 구매가는 그대로인데 국내가·순마진만 크게 뛰면 국내 호가 쪽 이상으로 본다.
    prev_margin = prev.get("margin")
    prev_jp = float(prev.get("jp") or 0)
    if prev_margin is not None and prev_jp > 0:
        jp_move = abs(jp_price_jpy / prev_jp - 1) * 100
        gain = margin_krw - float(prev_margin)
        floor = max(abs(float(prev_margin)), invested_krw * float(cfg.get("margin_spike_frac", 0.5)), 1.0)
        if (jp_move <= float(cfg.get("jp_stable_pct", 20)) and margin_krw > 0 and gain >= floor):
            return {
                "kind": "margin",
                "baseline_krw": prev_kr,
                "current_krw": int(kr_price_krw),
                "baseline_margin_krw": int(round(float(prev_margin))),
                "current_margin_krw": int(round(margin_krw)),
                "jump_pct": round((margin_krw / abs(float(prev_margin)) * 100), 1) if prev_margin else None,
                "baseline_at": prev.get("at"),
                "reason": (f"순마진이 직전 리포트({when} · {won(prev_margin)}) 대비 "
                           f"{won(gain)} 늘어남 — 일본 구매가는 그대로인데 국내가만 뛴 허수로 보고 제외"),
            }
    return None


def record_observation(hist: dict, card_id: str, now: datetime, jp_price_jpy: float,
                       kr_price_krw: int, margin_krw: float, spike: bool) -> None:
    arr = hist["cards"].setdefault(card_id, [])
    obs = {"at": now.isoformat(timespec="seconds"), "jp": int(round(float(jp_price_jpy))),
           "kr": int(kr_price_krw), "margin": int(round(float(margin_krw))), "spike": bool(spike)}
    if arr:
        last_at = _parse_at(arr[-1].get("at"))
        same = (last_at and (now - last_at).total_seconds() < 1800
                and arr[-1].get("kr") == obs["kr"] and arr[-1].get("jp") == obs["jp"])
        if same:                      # 30분 안의 같은 값은 새 관측으로 쌓지 않고 덮어쓴다
            arr[-1] = obs
            return
    arr.append(obs)
    del arr[:-HISTORY_MAX_OBS]


def save_history(hist: dict, now: datetime) -> None:
    cutoff = now - timedelta(days=HISTORY_KEEP_DAYS)
    for cid in list(hist["cards"]):
        obs = [o for o in hist["cards"][cid] if (_parse_at(o.get("at")) or now) >= cutoff]
        if obs:
            hist["cards"][cid] = obs[-HISTORY_MAX_OBS:]
        else:
            del hist["cards"][cid]
    hist["version"] = 1
    hist["updated_at"] = now.isoformat(timespec="seconds")
    os.makedirs(OUT_DIR, exist_ok=True)
    tmp = HISTORY_PATH + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(hist, f, ensure_ascii=False, indent=1)
    os.replace(tmp, HISTORY_PATH)


def breakeven_jpy(sell_krw: int, origin: str, weight: float, calc_cfg: dict,
                  ceiling_jpy: float) -> float | None:
    if _compute(0, sell_krw, origin, weight, calc_cfg)["net_margin_krw"] < 0:
        return None
    lo, hi = 0.0, max(1000.0, ceiling_jpy * 3)
    for _ in range(40):
        mid = (lo + hi) / 2
        if _compute(mid, sell_krw, origin, weight, calc_cfg)["net_margin_krw"] >= 0:
            lo = mid
        else:
            hi = mid
    return lo


def scan(cfg: dict, calc_cfg: dict, only: list[str] | None = None,
         games: list[str] | None = None, verbose: bool = True, sleep_s: float = 1.0,
         history: dict | None = None) -> dict:
    cards = cfg["cards"]
    if only:
        want = {x.strip() for x in only if x.strip()}
        cards = [c for c in cards if c["id"] in want]
    if games:
        want_g = {g.strip() for g in games if g.strip()}
        cards = [c for c in cards if c.get("game") in want_g]

    statuses: list[dict] = []
    rows: list[dict] = []
    skipped: list[dict] = []
    spikes: list[dict] = []
    hist = history if history is not None else {"version": 1, "cards": {}}
    discount = float(cfg.get("sell_discount_pct", 0)) / 100
    origin = cfg.get("origin", "JP")
    weight = float(cfg.get("weight_kg", 0.05))
    now = datetime.now(KST)
    today = now.date()

    for c in cards:
        game = c.get("game", "pokemon")
        rarity = c.get("rarity", "")
        parallel = bool(c.get("parallel", False))
        jp = cs.jp_lookup(game, c.get("jpSearch") or c["code"], c["code"], rarity=rarity,
                          parallel=parallel)
        statuses.append({**jp["status"], "card": c["id"], "side": "jp"})
        if not jp["found"] and c.get("jpName"):
            time.sleep(sleep_s)
            jp = cs.jp_lookup(game, f"{c['jpName']} {c['code']}", c["code"], rarity=rarity,
                              parallel=parallel, pages=1)
            statuses.append({**jp["status"], "card": c["id"], "side": "jp"})
        time.sleep(sleep_s)

        kr = cs.kr_lookup(c.get("krQuery") or c["code"], c["krCode"], max_pages=6)
        statuses.append({**kr["status"], "card": c["id"], "side": "kr"})
        if not kr["found"] and c.get("krUrl"):
            det = cs.kr_printing(c["krUrl"].replace(cs.TCGINDEX, ""))
            statuses.append({**kr["status"], "card": c["id"], "side": "kr"})
            if det["ok"] and det["lang"] == "ja" and cs.norm(det["code"]) == cs.norm(c["krCode"]):
                kr.update({"found": True, "price_krw": det["price_krw"], "as_of": det["as_of"],
                           "printing": det["code"], "url": det["url"]})
        time.sleep(sleep_s)

        if not jp["found"] or not kr["found"]:
            why = []
            if not jp["found"]:
                why.append("일본 구매가 미확인")
            if not kr["found"]:
                why.append("국내 일본판 시세 미확인")
            skipped.append({"id": c["id"], "name": c["koName"], "game": game, "reason": " · ".join(why)})
            if verbose:
                print(f"  · {c['id']} {c['koName']}: 제외 ({' · '.join(why)})", flush=True)
            continue

        stale = False
        if kr["as_of"]:
            try:
                stale = (today - datetime.strptime(kr["as_of"], "%Y-%m-%d").date()).days > MAX_KR_AGE_DAYS
            except ValueError:
                stale = False
        if stale:
            skipped.append({"id": c["id"], "name": c["koName"], "game": game,
                            "reason": f"국내 기준가가 {kr['as_of']} 기준(30일 초과)"})
            if verbose:
                print(f"  · {c['id']} {c['koName']}: 제외 (국내 기준가 {kr['as_of']})", flush=True)
            continue

        sell_ref = int(kr["price_krw"])
        sell_price = int(round(sell_ref * (1 - discount)))
        m = _compute(jp["price_jpy"], sell_price, origin, weight, calc_cfg)
        # 국내 등록가가 일본 소매가의 25배를 넘거나 10분의 1에 못 미치면 같은 판본이 아니라고 본다
        # (원피스·유희왕은 코드 안에 페러럴·프로모·재판이 섞여 있어 값이 몇 배~수십 배 갈린다).
        ratio = sell_ref / m["buy_krw"] if m["buy_krw"] else 0
        if ratio > float(cfg.get("max_kr_ratio", 25)) or ratio < float(cfg.get("min_kr_ratio", 0.1)):
            skipped.append({"id": c["id"], "name": c["koName"], "game": game,
                            "reason": f"국내가가 일본가의 {ratio:.1f}배 — 같은 판본이 아닌 것으로 보고 제외"})
            if verbose:
                print(f"  · {c['id']} {c['koName']}: 제외 (국내가/일본가 {ratio:.1f}배)", flush=True)
            continue

        # 이상치(허수 매물) 필터 — 직전 리포트의 국내가·순마진과 비교해 갑자기 튄 값을 뺀다.
        base = history_baseline(hist, c["id"], now, cfg)
        spike = detect_spike(cfg, jp["price_jpy"], sell_ref, m["net_margin_krw"],
                             m["invested_krw"], base)
        record_observation(hist, c["id"], now, jp["price_jpy"], sell_ref, m["net_margin_krw"], bool(spike))
        if spike:
            spikes.append({"id": c["id"], "name": c["koName"], "game": game, "rarity": c.get("rarityLabel") or rarity,
                           "jp_price_jpy": jp["price_jpy"], "kr_price_krw": sell_ref,
                           "net_margin_krw": m["net_margin_krw"], "roi_pct": m["roi_pct"], **spike})
            skipped.append({"id": c["id"], "name": c["koName"], "game": game, "reason": spike["reason"]})
            if verbose:
                print(f"  · {c['id']} {c['koName']}: 제외 (이상치 · {spike['reason']})", flush=True)
            continue
        bep = breakeven_jpy(sell_price, origin, weight, calc_cfg, jp["price_jpy"])
        gap = round((bep - jp["price_jpy"]) / jp["price_jpy"] * 100, 1) if bep and jp["price_jpy"] else None
        extreme = abs(m["roi_pct"]) >= float(cfg.get("extreme_roi_pct", 100))
        rows.append({
            "id": c["id"],
            "game": game,
            "gameKo": GAME_LABEL.get(game, (game, game))[0],
            "gameEn": GAME_LABEL.get(game, ("", game))[1],
            "code": c["code"], "krCode": c["krCode"],
            "set": c.get("set", ""), "setKo": c.get("setKo", ""),
            "number": c.get("number", ""), "total": c.get("total", ""),
            "rarity": c.get("rarityLabel") or rarity, "parallel": parallel,
            "koName": c["koName"], "enName": c.get("enName", ""), "jpName": c.get("jpName", ""),
            "cardNo": c.get("cardNo") or (f"{c['number']}/{c['total']}" if c.get("total") else ""),
            "lang": "ja",
            "jp_price_jpy": jp["price_jpy"],
            "jp_condition": jp["condition"] or "기준",
            "jp_price_cheap_jpy": jp.get("price_cheap_jpy") or jp["price_jpy"],
            "jp_stock": jp["stock"],
            "jp_name": jp["name"],
            "jp_url": jp["url"],
            "kr_price_krw": sell_ref,
            "kr_as_of": kr["as_of"],
            "kr_printing": kr["printing"],
            "kr_url": kr["url"],
            "kr_basis": "TCGIndex · 일어판 KREAM 판매 등록가(최저)",
            "sell_discount_pct": round(discount * 100, 1),
            "sale_ref_krw": sell_ref,
            "bep_jpy": int(round(bep)) if bep is not None else None,
            "bep_gap_pct": gap,
            "extreme": extreme,
            **m,
        })
        if verbose:
            print(f"  · [{game}] {c['koName']} {yen(jp['price_jpy'])} → {won(sell_price)} "
                  f"· 순마진 {won(m['net_margin_krw'])} (ROI {m['roi_pct']:+.1f}%)", flush=True)

    rows.sort(key=lambda r: r["net_margin_krw"], reverse=True)
    by_game: dict[str, dict] = {}
    for r in rows:
        g = by_game.setdefault(r["game"], {"items": 0, "positive": 0, "best": -10 ** 12})
        g["items"] += 1
        if r["net_margin_krw"] > 0:
            g["positive"] += 1
        g["best"] = max(g["best"], r["net_margin_krw"])
    for g in by_game.values():
        if g["best"] == -10 ** 12:
            g["best"] = 0

    return {"rows": rows, "skipped": skipped, "spikes": spikes, "statuses": statuses, "by_game": by_game,
            "history": hist,
            "counts": {"cards": len(cards), "resolved": len(rows),
                       "positive": sum(1 for r in rows if r["net_margin_krw"] > 0),
                       "buyable_at_retail": sum(1 for r in rows
                                                if r["bep_jpy"] is not None
                                                and r["bep_jpy"] >= r["jp_price_jpy"]),
                       "spikes": len(spikes),
                       "skipped": len(skipped)}}


# ---------------------------------------------------------------------------
# 리포트
# ---------------------------------------------------------------------------
def render_md(day: str, now: datetime, fx: dict, cfg: dict, calc_cfg: dict,
              result: dict, top_n: int) -> str:
    rows = result["rows"]
    counts = result["counts"]
    top = rows[:top_n]
    ch = calc_cfg["sell"]["channels"][CARD_CHANNEL]
    L: list[str] = []
    L.append(f"# 기념카드(TCG) 국내외 시세·마진 스캔 · {day}")
    L.append("")
    where = "GitHub Actions" if os.environ.get("GITHUB_ACTIONS") == "true" else "로컬 실행"
    L.append(f"- 생성: {now.strftime('%Y-%m-%d %H:%M')} KST ({where})")
    L.append(f"- 환율: JPY/KRW **{fx['jpy_krw']:,.4f}** · USD/KRW {fx['usd_krw']:,.2f} "
             f"({fx['source']}{', ' + fx['date'] if fx.get('date') else ''})")
    games = ", ".join(f"{GAME_LABEL.get(k, (k, k))[0]} {v['items']}"
                      for k, v in sorted(result["by_game"].items(), key=lambda kv: -kv[1]["items"]))
    L.append(f"- 비교: 카드 **{counts['cards']}종** 중 **{counts['resolved']}종** 확정 "
             f"· 순마진 플러스 {counts['positive']}종 · 지금 일본가로 사도 남는 카드 {counts['buyable_at_retail']}종")
    if counts.get("spikes"):
        L.append(f"- 이상치 제외: 국내가·순마진이 직전 리포트 대비 비정상 급등한 **{counts['spikes']}종**은 순위에서 뺐습니다(아래 '이상치로 제외한 카드').")
    L.append(f"- 게임: {games or '—'}")
    L.append("- 기준: **같은 언어판·같은 판본 코드끼리만** 비교합니다(일본판 카드의 일본 구매가 ↔ 같은 판본의 국내 시세).")
    L.append("")
    L.append(f"## 순마진 상위 {min(top_n, len(top))}종")
    L.append("")
    if not top:
        L.append("_오늘은 조건을 만족하는 카드가 없습니다._")
    else:
        L.append("| # | 카드 | 게임 | 일본 구매가 | 국내 기준가 | 총원가 | 판매가(기준−10%) | 순마진 | ROI | 손익분기 매입가 |")
        L.append("|---|---|---|---|---|---|---|---|---|---|")
        for i, r in enumerate(top, 1):
            mark = "🔴 " if r["net_margin_krw"] >= int(cfg["highlight_min_margin_krw"]) else ""
            flag = " ⚠️" if r["extreme"] else ""
            bep = yen(r["bep_jpy"]) if r["bep_jpy"] is not None else "0엔에도 손해"
            L.append(
                f"| {i} | {mark}{r['koName']} {r['rarity']} `{r['krCode']}`{flag} | {r['gameKo']} | "
                f"{yen(r['jp_price_jpy'])} | {won(r['kr_price_krw'])} | {won(r['invested_krw'])} | "
                f"{won(r['sell_price_krw'])} | **{won(r['net_margin_krw'])}** | {r['roi_pct']:+.1f}% | {bep} |")
    L.append("")
    if rows:
        L.append("## 계산 근거(상위 3종)")
        L.append("")
        for r in rows[:3]:
            L.append(f"### {r['koName']} {r['rarity']} · {r['setKo'] or r['gameKo']} `{r['krCode']}`")
            L.append(f"- 일본 구매가: {yen(r['jp_price_jpy'])} (카드러쉬, 상태 {r['jp_condition']}, "
                     f"재고 {r['jp_stock']}매) × {r['fx_rate']:,.4f}원 = {won(r['buy_krw'])} "
                     f"+ 카드수수료 {won(r['card_fee_krw'])}")
            L.append(f"- 국제 배송(배대지): {r['weight_kg']}kg 기준 {won(r['intl_shipping_krw'])}")
            taxed = "과세" if r["customs_taxable"] else f"면세(물품가 ≤ 한도 {won(r['customs_limit_krw'])})"
            L.append(f"- 관부가세: {taxed} · 관세 {r['customs_duty_rate_pct']:.0f}% {won(r['customs_duty_krw'])} "
                     f"+ 부가세 {won(r['customs_vat_krw'])} + 통관수수료 {won(r['customs_fee_krw'])} "
                     f"= {won(r['customs_total_krw'])}")
            L.append(f"- 국내 기준가: {won(r['kr_price_krw'])} ({r['kr_basis']}, {r['kr_as_of']} 확인) — {r['krCode']}")
            L.append(f"- 판매: {won(r['sell_price_krw'])} − 수수료 {won(r['sell_fee_krw'])} "
                     f"− 정액 {won(r['inspection_fee_krw'])} − 국내배송 {won(r['domestic_shipping_krw'])} "
                     f"= 정산 {won(r['settlement_krw'])}")
            L.append(f"- **순마진 {won(r['net_margin_krw'])} (ROI {r['roi_pct']:+.1f}%)** · "
                     f"손익분기 매입가 {yen(r['bep_jpy']) if r['bep_jpy'] is not None else '없음'}")
            L.append(f"- 링크: 일본 {r['jp_url']} · 국내 {r['kr_url']}")
            L.append("")
    L.append("## 읽는 법·주의")
    L.append("")
    L.append(f"- 판매가는 국내 기준가에서 **{cfg['sell_discount_pct']:.0f}%** 낮춘 값입니다. 기준가는 "
             "KREAM '판매 등록가(최저)'라 실제 체결은 더 낮을 수 있습니다.")
    L.append(f"- 국내 판매 채널은 **{ch.get('label', CARD_CHANNEL)}** 가정: 수수료 {ch['fee_pct']:.1f}% "
             f"+ 정액 {won(ch.get('inspection_fee_krw', 0))} + 국내배송 {won(ch.get('shipping_krw', 0))}.")
    L.append("- **손익분기 매입가**가 지금 일본 구매가보다 높아야 이 거래가 남습니다. 일본 소매가로는 대개 "
             "마이너스이므로, 그 아래로 사는 경로(샵 매입가·중고·경매)를 찾는 것이 핵심입니다.")
    L.append("- **상태·찍힘·가품 확인이 필수입니다.** 같은 카드라도 등급(PSA·BGS)과 상태에서 값이 몇 배 갈립니다. "
             "감정품과 상태 B·C(찍힘·눌림) 매물은 계산에서 뺐습니다.")
    L.append("- 원피스·유희왕은 같은 코드에 페러럴·프로모·재판 판본이 있어 값이 크게 갈립니다. 표의 값은 "
             "**판본 코드가 같은 페이지**에서만 읽었지만, 같은 코드 안에서도 일러스트(漫画絵 등) 차이가 있으니 "
             "결제 전 상품 이미지를 대조하세요.")
    L.append("- 카드 관세는 0%(인쇄물·카드게임용)로 잡았고, 물품가가 일본 발송 150달러를 넘으면 부가세 10%가 붙습니다.")
    L.append(f"- 국내 기준가가 직전 리포트(최근 {int(cfg.get('spike_lookback_days', 28))}일) 대비 **"
             f"{int(cfg.get('kr_spike_pct', 100))}% 이상** 뛰거나 일본 구매가는 그대로인데 순마진만 크게 뛴 항목은 "
             "단일 매물 허수로 보고 순위에서 제외합니다.")
    L.append("")
    if result.get("spikes"):
        L.append("## 이상치로 제외한 카드")
        L.append("")
        L.append("| 카드 | 게임 | 국내 기준가 | 직전 기준 | 변화 | 이유 |")
        L.append("|---|---|---|---|---|---|")
        for s in result["spikes"]:
            base = won(s.get("baseline_krw")) if s.get("baseline_krw") else "—"
            jump = f"{s['jump_pct']:+.0f}%" if s.get("jump_pct") is not None else "—"
            L.append(f"| {s['name']} {s.get('rarity') or ''} `{s['id']}` | {GAME_LABEL.get(s.get('game'), ('', ''))[0]} | "
                     f"{won(s.get('current_krw') or s.get('kr_price_krw'))} | {base} | {jump} | "
                     f"{s['kind'] == 'margin' and '순마진 급등' or '국내가 급등'} |")
        L.append("")
        L.append("_직전 리포트 값과 비교해 자동으로 뺐습니다. 실제로 오른 시세라면 기준값(최근 "
                 f"{int(cfg.get('spike_lookback_days', 28))}일 정상 관측)이 지난 뒤 다시 순위에 올라옵니다._")
        L.append("")
    if result["skipped"]:
        spike_ids = {s["id"] for s in result.get("spikes") or []}
        rest = [s for s in result["skipped"] if s["id"] not in spike_ids]
        if rest:
            L.append("## 이번에 뺀 카드")
            L.append("")
            for s in rest:
                L.append(f"- [{GAME_LABEL.get(s.get('game'), ('', ''))[0]}] {s['name']} `{s['id']}` — {s['reason']}")
            L.append("")
    L.append("## 소스 상태")
    L.append("")
    L.append("| 소스 | 결과 |")
    L.append("|---|---|")
    agg: dict[str, dict] = {}
    for st in result["statuses"]:
        key = f"{st['side']}:{st['source']}"
        a = agg.setdefault(key, {"ok": 0, "fail": 0, "err": ""})
        if st["http"] == 200 and st.get("objects"):
            a["ok"] += 1
        else:
            a["fail"] += 1
            a["err"] = a["err"] or (st.get("error") or f"http={st['http']}")
    for key, a in sorted(agg.items()):
        total = a["ok"] + a["fail"]
        mark = "✅" if not a["fail"] else ("⚠️" if a["ok"] else "❌")
        note = f"{a['ok']}/{total} 확보"
        if a["fail"]:
            note += f" · 실패 {a['fail']} ({a['err'][:40]})"
        L.append(f"| {key} | {mark} {note} |")
    L.append("")
    L.append("> 일본 구매가는 카드러쉬의 실제 판매가(세금 포함), 국내 시세는 TCGIndex가 (일어판) 판본 페이지에 "
             "적어 둔 KREAM 판매 등록가 최저값입니다. 두 값 모두 조회 시점 기준이며 재고·상태·환율에 따라 달라집니다.")
    L.append("")
    return "\n".join(L)


def run(top_n: int = 10, only: list[str] | None = None, games: list[str] | None = None,
        dry_run: bool = False, verbose: bool = True, sleep_s: float = 1.0) -> dict:
    """카드 스캔 1회. resell_scanner.py 가 호출한다."""
    now = datetime.now(KST)
    day = now.strftime("%Y-%m-%d")
    cfg = load_cfg()
    calc_cfg = calc.load_config()
    cache = os.path.join(REPO_ROOT, ".cache", "fx.json")
    fx = calc.fetch_fx(calc_cfg, cache)
    calc_cfg["_usd_krw"] = fx["usd_krw"]
    calc_cfg["_jpy_krw"] = fx["jpy_krw"]

    print(f"[cards] {day} · JPY/KRW {fx['jpy_krw']:,.4f} ({fx['source']})", flush=True)
    history = load_history()
    if not dry_run:
        seeded = seed_history_from_reports(history, now)
        if seeded:
            print(f"[cards] 이력 없음 → 지난 리포트에서 기준값 {seeded}건 시드", flush=True)
    result = scan(cfg, calc_cfg, only=only, games=games, verbose=verbose, sleep_s=sleep_s,
                  history=history)

    md = render_md(day, now, fx, cfg, calc_cfg, result, top_n)
    payload = {
        "kind": "cards",
        "date": day,
        "generated_at": now.isoformat(),
        "fx": fx,
        "basis": {
            "lang": "ja",
            "rule": "같은 언어판·같은 판본 코드끼리만 비교(일본판 구매가 ↔ 일본판 국내 시세)",
            "jp_sources": [{"game": g, "name": s["label"], "host": s["base"]} for g, s in cs.SHOPS.items()],
            "kr_source": {"name": "TCGIndex (tcgindex.org)", "price_kind": "KREAM 판매 등록가(최저)"},
            "sell_discount_pct": cfg["sell_discount_pct"],
            "channel": CARD_CHANNEL,
            "channel_label": calc_cfg["sell"]["channels"][CARD_CHANNEL].get("label", CARD_CHANNEL),
            "fee_pct": calc_cfg["sell"]["channels"][CARD_CHANNEL]["fee_pct"],
            "fixed_fee_krw": calc_cfg["sell"]["channels"][CARD_CHANNEL].get("inspection_fee_krw", 0),
            "shipout_krw": calc_cfg["sell"]["channels"][CARD_CHANNEL].get("shipping_krw", 0),
            "duty_rate_pct": calc_cfg["duty"]["duty_rate_pct"].get(CARD_ITEM_TYPE, 0),
            "de_minimis_usd": calc_cfg["duty"]["de_minimis_usd"].get("JP", 150),
            "games": {g: GAME_LABEL.get(g, (g, g))[0] for g in cs.SHOPS},
            "warnings": [
                "같은 판본 코드 기준 비교 · 상태/찍힘·가품 확인 필수",
                "국내 기준가는 KREAM 판매 등록가(최저)이며 실제 체결은 더 낮을 수 있음",
                "판매가는 국내 기준가에서 10% 낮춰 계산",
                "PSA·BGS 등 감정품과 상태 B·C 매물은 비교에서 제외",
                "원피스·유희왕은 같은 코드 안에서도 일러스트(페러럴) 차이가 있어 결제 전 이미지 대조 필요",
                f"국내 기준가·순마진이 직전 리포트(최근 {int(cfg.get('spike_lookback_days', 28))}일) 대비 "
                f"{int(cfg.get('kr_spike_pct', 100))}% 이상 또는 총원가 절반 이상 급등한 항목은 단일 매물 허수로 보고 제외",
            ],
        },
        "counts": result["counts"],
        "games": result["by_game"],
        "spikeFilter": {
            "krSpikePct": float(cfg.get("kr_spike_pct", 100)),
            "lookbackDays": int(cfg.get("spike_lookback_days", 28)),
            "marginSpikeFrac": float(cfg.get("margin_spike_frac", 0.5)),
            "baseline": "reports/resell-margin/cards-price-history.json (직전 정상 관측)",
            "excluded": len(result["spikes"]),
        },
        "spikes": result["spikes"],
        "skipped": result["skipped"],
        "sources": result["statuses"],
        "items": result["rows"],
        "highlights": [r for r in result["rows"]
                       if r["net_margin_krw"] >= int(cfg["highlight_min_margin_krw"])][:20],
    }

    if dry_run:
        print(md)
        return payload

    os.makedirs(OUT_DIR, exist_ok=True)
    save_history(result["history"], now)
    with open(os.path.join(OUT_DIR, f"cards-{day}.md"), "w", encoding="utf-8") as f:
        f.write(md)
    for name in (f"cards-{day}.json", "cards-latest.json"):
        with open(os.path.join(OUT_DIR, name), "w", encoding="utf-8") as f:
            json.dump(payload, f, ensure_ascii=False, indent=1)

    print(f"[cards] 확정 {result['counts']['resolved']}종 · 이상치 제외 {result['counts'].get('spikes', 0)}종 · 상위:")
    for r in result["rows"][:3]:
        print(f"   - [{r['gameKo']}] {r['koName']} {r['rarity']} {won(r['net_margin_krw'])} "
              f"(ROI {r['roi_pct']:+.1f}%)")
    print(f"[cards] 리포트: reports/resell-margin/cards-{day}.md")
    return payload


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--top", type=int, default=10)
    ap.add_argument("--only", default="", help="카드 id 쉼표 구분")
    ap.add_argument("--game", default="", help="pokemon,onepiece,yugioh")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--sleep", type=float, default=1.0, help="요청 간 간격(초)")
    args = ap.parse_args()
    only = [x for x in args.only.split(",") if x.strip()]
    games = [x for x in args.game.split(",") if x.strip()]
    run(top_n=args.top, only=only or None, games=games or None, dry_run=args.dry_run,
        sleep_s=args.sleep)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
