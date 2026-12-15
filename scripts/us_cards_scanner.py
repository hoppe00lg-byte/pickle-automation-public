#!/usr/bin/env python3
"""
us_cards_scanner.py — 영문판(en) 기념카드: 일본 소싱 → 미국 판매 마진
=====================================================================

`en/resell.html` 의 기념카드 섹션을 **미국 시장가(PriceCharting)** 기준으로 만든다.
(영문판 상품·명품은 StockX/GOAT/eBay 정적 수집이 막혀 있어 기존 데이터를 그대로 쓴다.)

  매입  카드러쉬(カードラッシュ) 일본판 카드 판매가(¥, 税込) — 같은 판본 코드·재고 있음
  판매  PriceCharting 'Ungraded(used)' 가격(US$) — 같은 일본판 세트·같은 카드 번호
        (영문판 카드를 사서 미국에 파는 것이 아니라, 일본판 카드를 미국 수집가에게 파는 거래다.
         그래서 PriceCharting 의 'Pokemon Japanese …' 세트 가격을 쓴다.)
  비용  eBay 트레이딩카드 최종가치수수료 13.25% + 주문당 $0.40,
        미국 수입 관세(일본산 12.5% — Section 301 톱업, MFN 0%인 9504.40 기준),
        통관·배송 대행 수수료 $3.00, 일본→미국 국제배송 ¥1,200, 미국 내 배송 $4.50

  ※ 2025-08-29 부로 $800 de minimis(Section 321)는 모든 국가·모든 운송수단에서 정지되었고
    (2026-06-24 CBP 규정으로 무기한화, 2027-07-01 폐지 예정), 2026-07-24 부터 일본산은
    Section 301 톱업으로 총 12.5% 관세가 적용된다. 따라서 '면세' 가정은 쓰지 않는다.

  python3 scripts/us_cards_scanner.py            # 전체
  python3 scripts/us_cards_scanner.py --only sv2a-201,OP13-118-SEC
  python3 scripts/us_cards_scanner.py --dry-run

출력
  reports/resell-margin/us-cards-YYYY-MM-DD.json / .md
  reports/resell-margin/us-cards-latest.json     (웹진 동기화용)
"""
from __future__ import annotations

import argparse
import gzip
import html
import io
import json
import os
import re
import sys
import time
import urllib.parse
from datetime import datetime, timedelta, timezone

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

import cards_sources as cs        # noqa: E402
import ja_sources as jsrc         # noqa: E402
import resell_calc as calc        # noqa: E402

REPO_ROOT = os.path.dirname(HERE)
OUT_DIR = os.path.join(REPO_ROOT, "reports", "resell-margin")
CARDS_CFG = os.path.join(HERE, "cards_config.json")
CFG = os.path.join(HERE, "us_cards_config.json")
KST = timezone(timedelta(hours=9))
GAME_LABEL = {"pokemon": ("포켓몬", "Pokémon"), "onepiece": ("원피스", "One Piece"),
              "yugioh": ("유희왕", "Yu-Gi-Oh!")}

ROW_RE = re.compile(r"<tr[^>]*>(.*?)</tr>", re.S)
PC_GAME_RE = re.compile(r"href=\"(https://www\.pricecharting\.com/game/[^\"]+)\"")


def load_json(path: str) -> dict:
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def usd(s: str) -> float:
    m = re.search(r"\$([\d,]+(?:\.\d{2})?)", s or "")
    return float(m.group(1).replace(",", "")) if m else 0.0


# ---------------------------------------------------------------------------
# PriceCharting
# ---------------------------------------------------------------------------
def pc_search(query: str) -> dict:
    url = ("https://www.pricecharting.com/search-products?q=" + urllib.parse.quote(query)
           + "&type=prices")
    # Accept 에 application/json 이 섞이면 PriceCharting 이 JSON 조각을 돌려준다(가격은 같지만 URL 이 없다).
    # 링크까지 얻으려고 HTML 만 요청한다.
    r = jsrc.fetch(url, headers={
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,"
                  "image/avif,image/webp,*/*;q=0.8",
        "Accept-Language": "en-US,en;q=0.9",
    })
    status = {"source": "pricecharting.com", "http": r["code"], "objects": 0,
              "error": (r["error"] or "")[:80]}
    rows: list[dict] = []
    if r["code"] == 200:
        for m in ROW_RE.finditer(r["text"]):
            row = m.group(1)
            g = PC_GAME_RE.search(row)
            if not g:
                continue
            cells = [re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", "", c))).strip()
                     for c in re.findall(r"<td[^>]*>(.*?)</td>", row, re.S)]
            cells = [c for c in cells if c]
            if not cells:
                continue
            # 셀 구성: [상품명, 세트명, 세트명, 가격…]
            name = cells[0]
            setname = cells[1] if len(cells) > 1 else ""
            price = usd(cells[2]) if len(cells) > 2 else 0.0
            rows.append({"name": name, "set": setname, "used_usd": price, "url": g.group(1)})
    status["objects"] = len(rows)
    return {"rows": rows, "status": status}


def pc_product(url: str) -> dict:
    r = jsrc.fetch(url)
    out = {"ok": False, "used_usd": 0.0, "url": url,
           "status": {"source": "pricecharting.com", "http": r["code"], "objects": 0,
                      "error": (r["error"] or "")[:80]}}
    if r["code"] != 200:
        return out
    m = re.search(r'id="used_price"[^>]*>\s*<span class="price js-price">\s*\$([\d,]+(?:\.\d{2})?)',
                  r["text"])
    if m:
        out.update({"ok": True, "used_usd": float(m.group(1).replace(",", ""))})
    out["status"]["objects"] = 1 if out["ok"] else 0
    return out


def card_number(code: str) -> str:
    """'SV2a 201/165' → '201' · 'OP13-118' → 'OP13-118'"""
    if "/" in code:
        return code.split(" ", 1)[1].split("/")[0]
    return code


def pc_match(card: dict, statuses: list[dict]) -> dict:
    """같은 일본판 세트 + 같은 카드 번호의 PriceCharting 상품."""
    num = card_number(card["code"])
    queries = [f"{card.get('enName') or card.get('jpName')} {num}"]
    if card["code"].startswith("OP"):
        queries.insert(0, f"{card.get('enName')} {card['code']}")
    for q in queries:
        res = pc_search(q)
        statuses.append({**res["status"], "card": card["id"], "side": "sell", "q": q})
        cands = []
        for row in res["rows"]:
            if "Japanese" not in row["set"]:
                continue
            if not row["used_usd"]:
                continue
            n = jsrc.norm(row["name"])
            if jsrc.norm(num) not in n:
                continue
            # 원피스·유희왕은 [Alternate Art] 같은 변형이 나란히 나온다 → 기본 일러스트 우선
            variant = "[" in row["name"] or "(" in row["name"].split("#")[-1]
            cands.append((variant, row))
        if not cands:
            if card["code"].startswith("OP"):
                time.sleep(0.3)
                continue
            continue
        cands.sort(key=lambda x: (x[0], -x[1]["used_usd"]))
        best = cands[0][1]
        return {"found": bool(best["used_usd"]), "used_usd": best["used_usd"],
                "title": best["name"], "set": best["set"], "url": best["url"],
                "candidates": len(cands), "variant": cands[0][0]}
    return {"found": False, "used_usd": 0.0, "title": "", "set": "", "url": "", "candidates": 0}


# ---------------------------------------------------------------------------
# 계산
# ---------------------------------------------------------------------------
def breakeven_jpy(fees: dict, used_usd: float, jpy_per_usd: float) -> float:
    """순마진 0이 되는 일본 매입가(엔)."""
    fee_pct = float(fees["ebay_fee_pct"]) / 100
    per_order = float(fees["ebay_per_order_usd"])
    ship_buyer = float(fees["ship_to_buyer_usd"])
    clearance = float(fees["clearance_usd"])
    ship_jp = float(fees["ship_jp_usd"])
    duty = float(fees["us_duty_pct"]) / 100

    def margin(buy_usd: float) -> float:
        duty_usd = buy_usd * duty
        return (used_usd * (1 - fee_pct) - per_order - ship_buyer
                - buy_usd - duty_usd - clearance - ship_jp)

    lo, hi = 0.0, used_usd * 3
    for _ in range(50):
        mid = (lo + hi) / 2
        if margin(mid) >= 0:
            lo = mid
        else:
            hi = mid
    return round(lo * jpy_per_usd)


def scan(cfg: dict, cards_cfg: dict, only: list[str] | None, verbose: bool = True) -> dict:
    fees = cfg["fees"]
    cards = cards_cfg["cards"]
    if only:
        want = {x.strip() for x in only}
        cards = [c for c in cards if c["id"] in want]

    jpy_krw = cfg["_jpy_krw"]
    usd_krw = cfg["_usd_krw"]
    jpy_per_usd = usd_krw / jpy_krw
    fee_pct = float(fees["ebay_fee_pct"]) / 100
    per_order = float(fees["ebay_per_order_usd"])
    ship_buyer = float(fees["ship_to_buyer_usd"])
    clearance = float(fees["clearance_usd"])
    ship_jp = float(fees["ship_jp_usd"])
    duty = float(fees["us_duty_pct"]) / 100

    statuses: list[dict] = []
    rows: list[dict] = []
    skipped: list[dict] = []

    for i, card in enumerate(cards, 1):
        head = f"[{i:>2}/{len(cards)}] {card['id']:<14}"
        jp = cs.jp_lookup(card.get("game", "pokemon"), card.get("jpSearch") or card["code"],
                          card["code"], rarity=card.get("rarity", ""),
                          parallel=bool(card.get("parallel", False)))
        statuses.append({**jp["status"], "card": card["id"], "side": "buy"})
        if not jp["found"] and card.get("jpName"):
            jp = cs.jp_lookup(card["game"], f"{card['jpName']} {card['code']}", card["code"],
                              rarity=card.get("rarity", ""), parallel=bool(card.get("parallel", False)),
                              pages=1)
            statuses.append({**jp["status"], "card": card["id"], "side": "buy"})
        sell = pc_match(card, statuses)
        if not jp["found"] or not sell["found"]:
            why = "카드러쉬 매칭 0건" if not jp["found"] else "PriceCharting 일본판 매칭 0건"
            skipped.append({"id": card["id"], "name": card.get("enName") or card["code"], "why": why})
            if verbose:
                print(f"{head} {why}", flush=True)
            continue

        buy_jpy = int(jp["price_jpy"])
        buy_usd = buy_jpy / jpy_per_usd
        duty_usd = buy_usd * duty
        gross = float(sell["used_usd"])
        fee_usd = gross * fee_pct + per_order
        invest = buy_usd + duty_usd + clearance + ship_jp
        margin_usd = gross - fee_usd - ship_buyer - invest
        roi = margin_usd / invest * 100 if invest else 0
        rows.append({
            "rank": 0, "id": card["id"], "game": card.get("game", "pokemon"),
            "gameKo": GAME_LABEL.get(card.get("game"), ("", ""))[0],
            "gameEn": GAME_LABEL.get(card.get("game"), ("", ""))[1],
            "code": card["code"], "rarity": card.get("rarity") or "",
            "nameKo": card.get("krName") or card.get("enName") or "",
            "nameEn": card.get("enName") or "",
            "nameJp": card.get("jpName") or "",
            "lang": "ja",
            "jp": buy_jpy, "jpCur": "JPY", "jpCond": jp.get("condition") or "",
            "jpStock": jp.get("stock") or 0, "jpUrl": jp.get("url") or "",
            "jpSource": "カードラッシュ 販売価格(税込)",
            "kr": round(gross, 2), "krCur": "USD", "krSource": "PriceCharting Ungraded",
            "krUrl": sell["url"], "krTitle": sell["title"], "krSet": sell["set"],
            "sell": round(gross - fee_usd, 2), "sellCur": "USD",
            "customs": round(duty_usd + clearance, 2),
            "shipping": round(ship_jp + ship_buyer, 2), "feeCur": "USD",
            "invested": round(invest, 2), "costCur": "USD",
            "margin": round(margin_usd, 2), "marginCur": "USD",
            "marginKrw": round(margin_usd * usd_krw),
            "roi": round(roi, 1),
            "bep": breakeven_jpy(fees, gross, jpy_per_usd), "bepCur": "JPY",
            "dutyPct": float(fees["us_duty_pct"]), "ebayFeePct": float(fees["ebay_fee_pct"]),
            "extreme": abs(roi) >= float(cfg.get("extreme_roi_pct", 200)),
            "fill": {
                "cur": "JPY", "price": buy_jpy, "fx": round(jpy_krw, 4),
                "local": 0, "intl": int(round(ship_jp * jpy_per_usd)), "forward": 0,
                "cat": "card", "duty": 0.0, "business": False,
                "sell": int(round((gross - fee_usd - ship_buyer) * usd_krw)),
                "fee": 0, "fixed": 0, "shipout": 0, "other": 0,
            },
        })
        if verbose:
            print(f"{head} 仕入 ¥{buy_jpy:>8,} → US ${gross:>8,.2f} ({sell['set'][:26]})"
                  f" · 純利益 ${margin_usd:+,.2f} ({roi:+.1f}%)", flush=True)

    rows.sort(key=lambda r: r["margin"], reverse=True)
    for n, r in enumerate(rows, 1):
        r["rank"] = n
    return {"rows": rows, "skipped": skipped, "statuses": statuses, "total": len(cards)}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--only", default="", help="카드 ID 쉼표 목록")
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args()

    cfg = load_json(CFG)
    cards_cfg = load_json(CARDS_CFG)
    rcfg = calc.load_config()
    fx = calc.fetch_fx(rcfg, os.path.join(REPO_ROOT, ".cache", "fx.json"))
    cfg["_jpy_krw"] = fx["jpy_krw"]
    cfg["_usd_krw"] = fx["usd_krw"]

    now = datetime.now(KST)
    day = now.strftime("%Y-%m-%d")
    only = [x.strip() for x in args.only.split(",") if x.strip()] or None
    print(f"[us-cards] {day} · ¥1={fx['jpy_krw']:.4f}원 · $1={fx['usd_krw']:,.2f}원"
          f" · \u00a51=${fx['usd_krw']/fx['jpy_krw']:.2f}", flush=True)

    res = scan(cfg, cards_cfg, only)
    rows = res["rows"]
    games: dict[str, int] = {}
    for r in rows:
        games[r["game"]] = games.get(r["game"], 0) + 1
    doc = {
        "version": 2, "kind": "cards", "lang": "en", "date": day,
        "generatedAt": now.isoformat(timespec="seconds"),
        "fx": {"jpyKrw": round(fx["jpy_krw"], 4), "usdKrw": round(fx["usd_krw"], 2),
               "usdJpy": round(fx["usd_krw"] / fx["jpy_krw"], 2),
               "source": fx["source"], "live": fx["live"]},
        "basis": cfg["basis"],
        "scan": {"cards": res["total"], "resolved": len(rows),
                 "positive": sum(1 for r in rows if r["margin"] > 0),
                 "shown": len(rows), "best": max((r["margin"] for r in rows), default=0)},
        "games": sorted([{"key": k, "count": v} for k, v in games.items()], key=lambda x: -x["count"]),
        "items": rows, "skipped": res["skipped"], "sources": res["statuses"],
    }
    print(f"[us-cards] 매칭 {len(rows)}/{res['total']} · 플러스 {doc['scan']['positive']}", flush=True)
    if args.dry_run:
        for r in rows[:8]:
            print(f"   - {r['nameEn']} {r['code']}: ¥{r['jp']:,} → ${r['kr']:,.2f}"
                  f" · ${r['margin']:+,.2f}", flush=True)
        return 0

    os.makedirs(OUT_DIR, exist_ok=True)
    md = [f"# 米国向けカード・マージン（日本仕入れ）· {day}", ""]
    md.append(f"- PriceCharting Ungraded / eBay 13.25% / 米国関税 {cfg['fees']['us_duty_pct']}%(日本産)")
    md.append(f"- マッチ {len(rows)}/{res['total']} · プラス {doc['scan']['positive']}")
    md.append("")
    md.append("| # | カード | 仕入(¥) | 米国価格($) | 純利益($) | ROI |")
    md.append("|---|---|---|---|---|---|")
    for r in rows:
        md.append(f"| {r['rank']} | {r['nameEn']} `{r['code']}` | {r['jp']:,} | {r['kr']:,.2f} | "
                  f"{r['margin']:+,.2f} | {r['roi']:+.1f}% |")
    if res["skipped"]:
        md.append("")
        md.append("## マッチしなかったカード")
        for s in res["skipped"]:
            md.append(f"- {s['id']} {s['name']} — {s['why']}")
    for name in (f"us-cards-{day}.md",):
        with open(os.path.join(OUT_DIR, name), "w", encoding="utf-8") as f:
            f.write("\n".join(md) + "\n")
    for name in (f"us-cards-{day}.json", "us-cards-latest.json"):
        with open(os.path.join(OUT_DIR, name), "w", encoding="utf-8") as f:
            json.dump(doc, f, ensure_ascii=False, indent=1)
    print(f"[us-cards] 리포트: reports/resell-margin/us-cards-{day}.md", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
