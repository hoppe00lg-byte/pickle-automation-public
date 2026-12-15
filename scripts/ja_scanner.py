#!/usr/bin/env python3
"""
ja_scanner.py — 일본판(ja) 3섹션 현지 시세 스캐너
=================================================

일본어판(`ja/resell.html`)이 쓰는 데이터를 **일본 현지 시세**로 만든다.
(한국어판·중국어판은 기존 한국 시세 파이프라인 그대로.)

  상품(goods)  스니커 = SNKRDUNK 최저가(스타일코드) · 전자/캠핑/생활 = 価格.com 최저가(税込)
               → 판매는 한국 시세(에누리 최저가 중앙값). 국제배송·관부가세·수수료 반영.
  명품(lux)    SNKRDUNK 브랜드|상품 검색 최저가 → 한국 시세(에누리). 위와 같은 계산.
  카드(cards)  카드러쉬 판매가(仕入れ) → SNKRDUNK 최저가(販売) 로 **일본 안에서** 되팔 때의
               마진. 스니단 판매수수료(9.5%)·스니단까지 배송비·송금수수료를 뺀다.

  python3 scripts/ja_scanner.py                 # 3섹션 모두
  python3 scripts/ja_scanner.py --only goods    # 한 섹션만
  python3 scripts/ja_scanner.py --limit 5 --dry-run

출력
  reports/resell-margin/ja-{goods,lux,cards}-YYYY-MM-DD.json
  reports/resell-margin/ja-{goods,lux,cards}-latest.json      (웹진 동기화용)
  reports/resell-margin/ja-{goods,lux,cards}-YYYY-MM-DD.md    (사람용)

원칙
  · 가격은 전부 실제 조회값. 매칭되지 않은 품목은 지어내지 않고 unmatched 로 남긴다.
  · 요청 간격 1초 이상(ja_sources 가 같은 호스트 연속 요청을 1.1초로 강제).
  · Yahoo!オークション은 /search/(현재 경매)만 — /closedsearch/(낙찰 이력)는 robots Disallow.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from datetime import datetime, timedelta, timezone

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

import cards_sources as cs        # noqa: E402
import global_sources as gsrc     # noqa: E402
import ja_sources as jsrc         # noqa: E402
import resell_calc as calc        # noqa: E402

REPO_ROOT = os.path.dirname(HERE)
OUT_DIR = os.path.join(REPO_ROOT, "reports", "resell-margin")
CFG_PATH = os.path.join(HERE, "ja_config.json")
CARDS_CFG_PATH = os.path.join(HERE, "cards_config.json")
KST = timezone(timedelta(hours=9))

CAT_LABEL = {
    "sneakers": ("스니커즈", "Sneakers", "スニーカー"),
    "electronics": ("전자기기", "Electronics", "電子機器"),
    "camping": ("캠핑용품", "Camping gear", "キャンプ用品"),
    "household": ("생활용품", "Home goods", "生活用品"),
    "lux": ("명품·컨템", "Luxury & contemporary", "ラグジュアリー"),
}
GAME_LABEL = {"pokemon": ("포켓몬", "Pokémon", "ポケモン"),
              "onepiece": ("원피스", "One Piece", "ワンピース"),
              "yugioh": ("유희왕", "Yu-Gi-Oh!", "遊戯王")}
UNIT = {"JPY": "¥", "USD": "US$", "KRW": "₩"}


def load_cfg() -> dict:
    with open(CFG_PATH, encoding="utf-8") as f:
        return json.load(f)


def won(n) -> str:
    n = int(round(n or 0))
    return ("-" if n < 0 else "") + f"{abs(n):,}원"


def yenv(n) -> str:
    n = int(round(n or 0))
    return ("-" if n < 0 else "") + f"¥{abs(n):,}"


# ---------------------------------------------------------------------------
# 상품 · 명품 — 일본에서 사서 한국에 팔 때
# ---------------------------------------------------------------------------
def buy_price(item: dict, statuses: list[dict]) -> dict:
    buy = item.get("buy") or {}
    if buy.get("type") == "snkrdunk":
        r = jsrc.snkr_pick(buy.get("q") or item["name_en"], buy.get("must") or [],
                           want_code=buy.get("code") or "", exclude=buy.get("exclude"),
                           pick=buy.get("pick") or "min")
        statuses.append({**r["status"], "key": item["key"], "side": "buy"})
        return {"found": r["found"], "price_jpy": r["price_jpy"], "title": r["title"],
                "url": r["url"], "source": "SNKRDUNK 最安",
                "detail": (f"후보 {r['candidates']}건" if r["found"] else "매칭 0건")}
    if buy.get("type") == "kakaku":
        r = jsrc.kakaku_pick(buy.get("q") or item["model"], buy.get("must") or [],
                             exclude=buy.get("exclude"))
        statuses.append({**r["status"], "key": item["key"], "side": "buy"})
        return {"found": r["found"], "price_jpy": r["price_jpy"], "title": r["title"],
                "url": r["url"], "source": f"価格.com 最安({r['shops']}店)",
                "detail": (f"후보 {r['candidates']}건" if r["found"] else "매칭 0건")}
    return {"found": False, "price_jpy": 0, "title": "", "url": "", "source": "?",
            "detail": "buy 정의 없음"}


def kr_price(item: dict, statuses: list[dict]) -> dict:
    kr = item.get("kr") or {}
    if not kr.get("q"):
        return {"found": False, "price": 0, "name": "", "url": "", "detail": "국내 검색어 없음"}
    r = gsrc.enuri_best(kr["q"], kr.get("must") or [], kr.get("exclude"))
    statuses.append({**r["status"], "key": item["key"], "side": "sell"})
    return {"found": r["found"], "price": r["price"], "name": r["name"], "url": r["url"],
            "min": r["min"], "max": r["max"], "n": r["n"],
            "detail": f"에누리 {r['n']}건" if r["found"] else "국내 매칭 0건"}


def scan_goods(items: list[dict], cfg: dict, ccfg: dict, verbose: bool = True) -> dict:
    gcfg = ccfg.get("scan") or {}
    min_ratio = float(gcfg.get("kr_min_ratio", 0.35))
    max_ratio = float(gcfg.get("lux_max_ratio", 2.2))
    statuses: list[dict] = []
    rows: list[dict] = []
    unmatched: list[dict] = []

    for i, item in enumerate(items, 1):
        head = f"[{i:>2}/{len(items)}] {item['name_ko'][:24]:<26}"
        b = buy_price(item, statuses)
        k = kr_price(item, statuses)
        if not b["found"]:
            unmatched.append({"key": item["key"], "name_ko": item["name_ko"], "cat": item["cat"],
                              "reason": "일본 최저가 미확인", "detail": b["detail"]})
            if verbose:
                print(f"{head} 일본 최저가 미확인 ({b['source']})", flush=True)
            continue
        if not k["found"]:
            unmatched.append({"key": item["key"], "name_ko": item["name_ko"], "cat": item["cat"],
                              "reason": "한국 시세 미확인", "detail": k["detail"]})
            if verbose:
                print(f"{head} ¥{b['price_jpy']:,} → 한국 시세 미확인", flush=True)
            continue

        m = calc.compute(
            price_local=b["price_jpy"], currency="JPY", origin="JP",
            item_type=item.get("item_type", "default"), weight_kg=item.get("weight_kg"),
            domestic_price_krw=k["price"], cfg=cfg,
        )
        ratio = k["price"] / m["buy_krw"] if m["buy_krw"] else 0
        if ratio < min_ratio:
            unmatched.append({"key": item["key"], "name_ko": item["name_ko"], "cat": item["cat"],
                              "reason": "한국가 비정상(모델 불일치 의심)",
                              "detail": f"{k['price']:,}원 / 일본가 환산 {m['buy_krw']:,}원"})
            if verbose:
                print(f"{head} 한국가 {k['price']:,}원 — 모델 불일치 의심으로 제외", flush=True)
            continue
        if item.get("cat") == "lux" and ratio > max_ratio:
            unmatched.append({"key": item["key"], "name_ko": item["name_ko"], "cat": item["cat"],
                              "reason": f"한국가가 일본가의 {max_ratio:.1f}배 초과(모델 불일치 의심)",
                              "detail": f"{k['price']:,}원 / 일본가 환산 {m['buy_krw']:,}원"})
            if verbose:
                print(f"{head} 한국가 {k['price']:,}원 — 다른 모델로 보고 제외", flush=True)
            continue

        idx = item["cat"]
        row = {
            "key": item["key"], "cat": "sneakers" if idx == "sneakers" else idx,
            "catKo": CAT_LABEL.get(idx, (idx, idx, idx))[0],
            "catEn": CAT_LABEL.get(idx, (idx, idx, idx))[1],
            "nameKo": item["name_ko"], "nameEn": item.get("name_en") or item["name_ko"],
            "nameJa": item.get("name_ja") or item.get("name_en") or item["name_ko"],
            "model": item.get("model") or "", "origin": "JP",
            "cur": "JPY", "price": round(b["price_jpy"], 2), "priceKind": "live",
            "buySource": b["source"], "buyTitle": b["title"],
            "invested": m["invested_krw"], "customs": m["customs_total_krw"],
            "ict": m["customs_individual_tax_krw"],
            "domestic": m["domestic_price_krw"], "sell": m["sell_price_krw"],
            "margin": m["net_margin_krw"], "roi": m["roi_pct"],
            "krName": k["name"], "krN": k["n"], "krLow": k["min"], "krHigh": k["max"],
            "overseasUrl": b["url"], "krUrl": k["url"],
            "fx": m["fx_rate"], "intl": m["intl_shipping_krw"], "cardFee": m["card_fee_krw"],
            "dutyPct": m["customs_duty_rate_pct"], "taxable": m["customs_taxable"],
            "sellFee": m["sell_fee_krw"], "shipout": m["domestic_shipping_krw"],
            "fill": {
                "cur": "JPY", "price": round(b["price_jpy"], 2), "fx": round(m["fx_rate"], 4),
                "local": 0, "intl": m["intl_shipping_krw"], "forward": 0,
                "cat": {"sneakers": "shoes", "electronics": "tech", "camping": "sports",
                        "household": "custom", "lux": "apparel"}.get(idx, "custom"),
                "duty": round(m["customs_duty_rate_pct"], 1),
                "business": bool(m["customs_taxable"]), "sell": m["sell_price_krw"],
                "fee": round(m["sell_fee_krw"] / m["sell_price_krw"] * 100, 2) if m["sell_price_krw"] else 0,
                "fixed": 0, "shipout": m["domestic_shipping_krw"],
                "other": m["card_fee_krw"] + m["customs_fee_krw"],
            },
        }
        rows.append(row)
        if verbose:
            print(f"{head} ¥{b['price_jpy']:>9,} ({b['source']}) → 한국 {k['price']:>9,}원"
                  f" · 순마진 {m['net_margin_krw']:+,}원 ({m['roi_pct']:+.1f}%)", flush=True)

    rows.sort(key=lambda r: r["margin"], reverse=True)
    for n, r in enumerate(rows, 1):
        r["rank"] = n
    return {"rows": rows, "unmatched": unmatched, "statuses": statuses}


def build_payload(kind: str, day: str, now: datetime, fx: dict, res: dict,
                  basis: dict, items_total: int, extra: dict | None = None) -> dict:
    rows = res["rows"]
    best = max((r["margin"] for r in rows), default=0)
    cats: dict[str, int] = {}
    for r in rows:
        cats[r["cat"]] = cats.get(r["cat"], 0) + 1
    doc = {
        "version": 2, "kind": kind, "lang": "ja", "date": day,
        "generatedAt": now.isoformat(timespec="seconds"),
        "fx": {"usdKrw": round(fx["usd_krw"], 2), "jpyKrw": round(fx["jpy_krw"], 4),
               "source": fx["source"], "live": fx["live"]},
        "basis": basis,
        "scan": {"watched": items_total, "matched": len(rows),
                 "positive": sum(1 for r in rows if r["margin"] > 0),
                 "shown": len(rows), "best": best},
        "categories": sorted([{"key": k, "count": v} for k, v in cats.items()],
                             key=lambda x: -x["count"]),
        "items": rows,
        "unmatched": res["unmatched"],
        "sources": res["statuses"],
    }
    if extra:
        doc.update(extra)
    return doc


# ---------------------------------------------------------------------------
# 기념카드 — 일본에서 사서 일본에서 팔 때
# ---------------------------------------------------------------------------
def snkr_card(card: dict, statuses: list[dict]) -> dict:
    """SNKRDUNK 에서 같은 판본(세트 코드) + 같은 레어도 타일의 최저가."""
    code = card["code"]                       # 'SV2a 201/165' · 'OP13-118' · 'TRC1-JP000'
    num = ""
    if "/" in code:
        set_code, nums = code.split(" ", 1)
        num = nums.split("/")[0]
        query = f"{card.get('jpName') or card.get('enName') or ''} {set_code}".strip()
        must = [set_code, nums]
    else:
        set_code, num = "", ""
        query = code
        must = [code]
    if card.get("rarity"):
        must.append(card["rarity"])
    r = jsrc.snkr_pick(query, must, want_code="" if "/" in code else code,
                       exclude=["PSA", "BGS", "鑑定"])
    statuses.append({**r["status"], "card": card["id"], "side": "sell"})
    if r["found"]:
        return {"found": True, "price_jpy": r["price_jpy"], "title": r["title"],
                "url": r["url"], "candidates": r["candidates"], "source": "SNKRDUNK 最安"}
    # 스니단에 없는 카드(주로 유희왕)는 야후옥션 현재 경매가 중앙값으로 대체한다.
    # /search/ 만 쓴다(낙찰 이력 /closedsearch/ 는 robots.txt Disallow).
    yq = f"{card.get('jpName') or card.get('enName') or ''} {code}".strip()
    ym = jsrc.yahoo_median(yq, [code])
    statuses.append({**ym["status"], "card": card["id"], "side": "sell_yahoo"})
    if ym["found"]:
        return {"found": True, "price_jpy": ym["median_trim_jpy"] or ym["median_jpy"],
                "title": f"ヤフオク現在価格 中央値 (n={ym['n']})",
                "url": "https://auctions.yahoo.co.jp/search/search?p=" + __import__("urllib.parse", fromlist=["quote"]).quote(yq),
                "candidates": ym["n"], "source": "Yahoo!オークション 現在価格(中央値)"}
    return {"found": False, "price_jpy": 0, "title": "", "url": "", "candidates": 0}


def scan_cards(ccfg: dict, jcfg: dict, cfg: dict, only: list[str] | None = None,
               verbose: bool = True) -> dict:
    cards = ccfg["cards"]
    if only:
        want = {x.strip() for x in only}
        cards = [c for c in cards if c["id"] in want]

    fees = cfg["sell"]["channels"]["snkrdunk_card"]
    fee_pct = float(fees["fee_pct"])
    ship_jpy = int(fees.get("shipping_jpy", 500))
    transfer_jpy = int(fees.get("transfer_jpy", 300))
    buy_ship_jpy = int(jcfg.get("fees", {}).get("card_buy_ship_jpy", 0))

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
        sell = snkr_card(card, statuses)
        if not jp["found"] or not sell["found"]:
            why = "카드러쉬 매칭 0건" if not jp["found"] else "스니단 매칭 0건"
            skipped.append({"id": card["id"], "name": card.get("jpName") or card["code"], "why": why})
            if verbose:
                print(f"{head} {why}", flush=True)
            continue

        buy = int(jp["price_jpy"])
        gross = int(sell["price_jpy"])
        fee = round(gross * fee_pct / 100)
        net = gross - fee - ship_jpy - transfer_jpy
        cost = buy + buy_ship_jpy
        margin = net - cost
        roi = margin / cost * 100 if cost else 0
        rows.append({
            "rank": 0, "id": card["id"], "game": card.get("game", "pokemon"),
            "gameKo": GAME_LABEL.get(card.get("game"), ("", "", ""))[0],
            "gameEn": GAME_LABEL.get(card.get("game"), ("", "", ""))[1],
            "code": card["code"], "cardNo": card.get("cardNo") or "",
            "rarity": card.get("rarity") or "",
            "nameKo": card.get("krName") or card.get("enName") or card.get("jpName") or "",
            "nameEn": card.get("enName") or "",
            "nameJp": card.get("jpName") or "",
            "lang": "ja",
            "jp": buy, "jpCur": "JPY", "jpCond": jp.get("condition") or "",
            "jpStock": jp.get("stock") or 0, "jpUrl": jp.get("url") or "",
            "jpSource": "カードラッシュ 販売価格(税込)",
            "kr": gross, "krCur": "JPY", "krSource": sell.get("source") or "SNKRDUNK 最安",
            "krUrl": sell["url"], "krTitle": sell["title"],
            "sell": net, "sellCur": "JPY",
            "customs": fee, "shipping": ship_jpy + transfer_jpy, "feeCur": "JPY",
            "invested": cost, "costCur": "JPY",
            "margin": margin, "marginCur": "JPY",
            "marginKrw": round(margin * jcfg["_jpy_krw"]),
            "roi": round(roi, 1),
            "bep": net, "bepCur": "JPY",
            "extreme": abs(roi) >= float(ccfg.get("extreme_roi_pct", 200)),
            "fill": {
                "cur": "JPY", "price": buy, "fx": round(jcfg["_jpy_krw"], 4),
                "local": 0, "intl": buy_ship_jpy, "forward": 0, "cat": "card", "duty": 0,
                "business": False, "sell": net, "fee": round(fee / gross * 100, 2) if gross else 0,
                "fixed": 0, "shipout": ship_jpy + transfer_jpy, "other": 0,
            },
        })
        if verbose:
            print(f"{head} 仕入 ¥{buy:>8,} → 販売 ¥{gross:>8,} (手取り ¥{net:>8,})"
                  f" · 純利益 {margin:+,}円 ({roi:+.1f}%)", flush=True)

    rows.sort(key=lambda r: r["margin"], reverse=True)
    for n, r in enumerate(rows, 1):
        r["rank"] = n
    return {"rows": rows, "skipped": skipped, "statuses": statuses}


# ---------------------------------------------------------------------------
# 리포트
# ---------------------------------------------------------------------------
def render_md(kind: str, day: str, now: datetime, doc: dict) -> str:
    rows = doc["items"]
    scan = doc.get("scan") or {}
    watched = scan.get("watched") or scan.get("cards") or 0
    matched = scan.get("matched") or scan.get("resolved") or 0
    L = [f"# リセール・マージン スキャン（日本基準）· {day}", ""]
    L.append(f"- 作成: {now.strftime('%Y-%m-%d %H:%M')} KST")
    L.append(f"- 為替: ¥1 = {doc['fx']['jpyKrw']:.4f}원 · $1 = {doc['fx']['usdKrw']:,.2f}원"
             f" ({doc['fx']['source']})")
    L.append(f"- 対象 {watched}件 → マッチ {matched}件"
             f" · プラス {scan.get('positive', 0)}件")
    L.append("")
    L.append("| # | 商品 | 仕入れ(日本) | 販売 | 純利益 |")
    L.append("|---|---|---|---|---|")
    for r in rows[:20]:
        name = r.get("nameKo") or r.get("nameJp") or ""
        if kind == "cards":
            L.append(f"| {r['rank']} | {r['nameJp']} `{r['code']}` | {yenv(r['jp'])} | "
                     f"{yenv(r['kr'])} | {yenv(r['margin'])} |")
        else:
            L.append(f"| {r['rank']} | {name[:28]} | ¥{r['price']:,.0f} ({r.get('buySource','')}) | "
                     f"{won(r['domestic'])} | {won(r['margin'])} |")
    L.append("")
    if doc.get("unmatched") or doc.get("skipped"):
        L.append("## マッチしなかったもの")
        L.append("")
        for u in (doc.get("unmatched") or []):
            L.append(f"- {u['name_ko']} — {u['reason']} ({u['detail']})")
        for s in (doc.get("skipped") or []):
            L.append(f"- {s['id']} {s['name']} — {s['why']}")
        L.append("")
    return "\n".join(L)


def write(kind: str, day: str, now: datetime, doc: dict) -> None:
    os.makedirs(OUT_DIR, exist_ok=True)
    with open(os.path.join(OUT_DIR, f"ja-{kind}-{day}.md"), "w", encoding="utf-8") as f:
        f.write(render_md(kind, day, now, doc))
    for name in (f"ja-{kind}-{day}.json", f"ja-{kind}-latest.json"):
        with open(os.path.join(OUT_DIR, name), "w", encoding="utf-8") as f:
            json.dump(doc, f, ensure_ascii=False, indent=1)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--only", default="", help="goods,lux,cards 중 선택")
    ap.add_argument("--limit", type=int, default=0, help="각 섹션 앞에서 N개만")
    ap.add_argument("--cards", default="", help="카드 ID 쉼표 목록")
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args()

    jcfg = load_cfg()
    with open(CARDS_CFG_PATH, encoding="utf-8") as f:
        card_cfg = json.load(f)
    ccfg = calc.load_config()
    cache = os.path.join(REPO_ROOT, ".cache", "fx.json")
    fx = calc.fetch_fx(ccfg, cache)
    ccfg = dict(ccfg)
    ccfg["_usd_krw"] = fx["usd_krw"]
    ccfg["_jpy_krw"] = fx["jpy_krw"]
    ccfg["_fx"] = calc.fx_map(fx)
    jcfg["_jpy_krw"] = fx["jpy_krw"]

    now = datetime.now(KST)
    day = now.strftime("%Y-%m-%d")
    want = {x.strip() for x in args.only.split(",") if x.strip()} or {"goods", "lux", "cards"}

    goods_items = [i for i in jcfg["items"] if i["cat"] != "lux"]
    lux_items = [i for i in jcfg["items"] if i["cat"] == "lux"]
    if args.limit:
        goods_items = goods_items[:args.limit]
        lux_items = lux_items[:args.limit]

    print(f"[ja] {day} · ¥1 = {fx['jpy_krw']:.4f}원 · $1 = {fx['usd_krw']:,.2f}원", flush=True)

    if "goods" in want and goods_items:
        res = scan_goods(goods_items, ccfg, jcfg)
        doc = build_payload("goods", day, now, fx, res, jcfg["basis"]["goods"], len(goods_items))
        print(f"[ja:goods] 매칭 {len(res['rows'])}/{len(goods_items)} · 플러스 {doc['scan']['positive']}",
              flush=True)
        if not args.dry_run:
            write("goods", day, now, doc)

    if "lux" in want and lux_items:
        res = scan_goods(lux_items, ccfg, jcfg)
        doc = build_payload("lux", day, now, fx, res, jcfg["basis"]["lux"], len(lux_items))
        print(f"[ja:lux] 매칭 {len(res['rows'])}/{len(lux_items)} · 플러스 {doc['scan']['positive']}",
              flush=True)
        if not args.dry_run:
            write("lux", day, now, doc)

    if "cards" in want:
        only = [x.strip() for x in args.cards.split(",") if x.strip()] or None
        res = scan_cards(card_cfg, jcfg, ccfg, only=only)
        rows = res["rows"]
        best = max((r["margin"] for r in rows), default=0)
        games: dict[str, int] = {}
        for r in rows:
            games[r["game"]] = games.get(r["game"], 0) + 1
        total = len(only) if only else len(card_cfg["cards"])
        doc = {
            "version": 2, "kind": "cards", "lang": "ja", "date": day,
            "generatedAt": now.isoformat(timespec="seconds"),
            "fx": {"jpyKrw": round(fx["jpy_krw"], 4), "usdKrw": round(fx["usd_krw"], 2),
                   "source": fx["source"], "live": fx["live"]},
            "basis": jcfg["basis"]["cards"],
            "scan": {"cards": total, "resolved": len(rows),
                     "positive": sum(1 for r in rows if r["margin"] > 0),
                     "shown": len(rows), "best": best},
            "games": sorted([{"key": k, "count": v} for k, v in games.items()],
                            key=lambda x: -x["count"]),
            "items": rows, "skipped": res["skipped"], "sources": res["statuses"],
        }
        print(f"[ja:cards] 확정 {len(rows)}/{total} · 플러스 {doc['scan']['positive']}", flush=True)
        if not args.dry_run:
            write("cards", day, now, doc)
        else:
            for r in rows[:6]:
                print(f"   - {r['nameJp']} {r['code']}: 仕入 ¥{r['jp']:,} → 販売 ¥{r['kr']:,}"
                      f" · {r['margin']:+,}円", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
