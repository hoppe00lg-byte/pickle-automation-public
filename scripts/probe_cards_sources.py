#!/usr/bin/env python3
"""
probe_cards_sources.py — 기념카드(TCG) 시세 소스 점검·후보 발굴
================================================================

새 카드 소스를 붙이기 전에 '해외 데이터센터 IP에서 실제로 가격이 읽히는지'를 확인하고,
국내(TCGIndex)와 해외(일본 카드샵) 양쪽이 맞아떨어지는 카드 후보를 뽑는다.

  python3 scripts/probe_cards_sources.py --game onepiece --terms "ルフィ,ゾロ,ナミ"
  python3 scripts/probe_cards_sources.py --game yugioh --terms "青眼の白龍" --limit 20
  python3 scripts/probe_cards_sources.py --codes "ST30-012,OP01-001" --game onepiece
  python3 scripts/probe_cards_sources.py --hosts          # 소스 응답만 확인

원칙
  · 국내 시세는 TCGIndex가 (일어판) 페이지에 적어 둔 KREAM 판매 등록가(최저)만 쓴다.
    같은 코드라도 판본(페러렐·프로모)이 다르면 값이 몇 배 갈리므로, 판본 코드(예: OP01-001-L-P)가
    정확히 같은 페이지만 채택한다.
  · 해외 구매가는 카드러쉬(포켓몬·원피스)·카드라보(유희왕)의 실제 판매가 중 '기본 판본 + 재고 있음'만 쓴다.
    감정품(PSA·BGS)·페러렐·상태 B는 뺀다.
"""
from __future__ import annotations

import argparse
import html
import json
import re
import sys
import time
import urllib.parse

sys.path.insert(0, __file__.rsplit("/", 1)[0])
from resell_sources import fetch  # noqa: E402

TCGINDEX = "https://tcgindex.org"
SHOPS = {
    "cardrush_pokemon": "https://www.cardrush-pokemon.jp",
    "cardrush_op": "https://www.cardrush-op.jp",
    "cardrush_jp": "https://www.cardrush.jp",      # 유희왕 · 포켓몬 · 원피스(본점)
}

_COND_RE = re.compile(r"〔状態([A-Z0-9+\-]+)〕")
_RARITY_RE = re.compile(r"【([^】]{1,24})】")
_POKE_NUM_RE = re.compile(r"\{(\d+)/([^}]+)\}")
_OP_CODE_RE = re.compile(r"\{([A-Z0-9]{2,8}(?:-[A-Z0-9]{1,6}){0,3})\}")
_BARE_CODE_RE = re.compile(r"\b([A-Z]{2,5}\d{0,2}-(?:JP)?\d{1,4})\b")
_PRINT_LINK_RE = re.compile(
    r'<a href="(/market/printings/[^"]+)" class="marketProductCardLink" aria-label="([^"]+)"')
_GRADE_WORDS = ("PSA", "BGS", "ARS", "鑑定", "鑑定済", "CGC")


def norm(s: str) -> str:
    return re.sub(r"[^A-Z0-9]", "", (s or "").upper())


# ---------------------------------------------------------------------------
# 카드러쉬(포켓몬·원피스)
# ---------------------------------------------------------------------------
def cardrush_items(base: str, query: str, pages: int = 2) -> dict:
    items: list[dict] = []
    status = {"source": base, "http": 0, "objects": 0, "error": ""}
    for page in range(1, max(1, pages) + 1):
        url = f"{base}/product-list?keyword={urllib.parse.quote(query)}"
        if page > 1:
            url += f"&page={page}"
        r = fetch(url, timeout=30)
        status["http"] = r["code"] or status["http"]
        if r["code"] != 200:
            status["error"] = (r["error"] or f"http={r['code']}")[:80]
            break
        blocks = re.findall(r'<div class="item_data" data-product-id="(\d+)">(.*?)</li>', r["text"], re.S)
        if not blocks:
            break
        for pid, block in blocks:
            nm = re.search(r'<span class="goods_name">(.*?)</span>\s*<wbr', block, re.S)
            name = re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", "", nm.group(1)))).strip() if nm else ""
            model = re.search(r'<span class="model_number_value">(.*?)</span>', block, re.S)
            set_code = re.sub(r"<[^>]+>", "", model.group(1)).strip() if model else ""
            price = re.search(r'<span class="figure">([\d,]+)円', block)
            stock = re.search(r"在庫数\s*([\d,]+)枚", block)
            rarity = _RARITY_RE.search(name)
            cond = _COND_RE.search(name)
            num = _POKE_NUM_RE.search(name)
            op = _OP_CODE_RE.search(name)
            code = ""
            if op and not op.group(1).startswith("-"):
                code = op.group(1)          # OP01-001 · QCCP-JP001
            elif num:
                code = f"{set_code} {num.group(1)}/{num.group(2)}"
            items.append({
                "id": pid, "name": name, "set_code": set_code,
                "code": code,
                "rarity": rarity.group(1).strip() if rarity else "",
                "condition": cond.group(1) if cond else "",
                "price_jpy": int(price.group(1).replace(",", "")) if price else 0,
                "stock": int(stock.group(1).replace(",", "")) if stock else 0,
                "url": f"{base}/product/{pid}",
            })
        if len(blocks) < 20:
            break
    status["objects"] = len(items)
    return {"items": items, "status": status}


# ---------------------------------------------------------------------------
# TCGIndex — 국내(한국) 시세
# ---------------------------------------------------------------------------
def tcg_printings(query: str) -> dict:
    r = fetch(f"{TCGINDEX}/search?q={urllib.parse.quote(query)}")
    status = {"source": "tcgindex.org", "http": r["code"], "objects": 0, "error": (r["error"] or "")[:80]}
    links = [(h, html.unescape(l)) for h, l in _PRINT_LINK_RE.findall(r["text"])]
    status["objects"] = len(links)
    return {"links": links, "status": status}


def tcg_printing(href: str) -> dict:
    p = fetch(f"{TCGINDEX}{href}")
    out = {"url": f"{TCGINDEX}{href}", "ok": False, "price_krw": 0, "as_of": "", "code": "",
           "lang": "", "label": "", "title": ""}
    if p["code"] != 200:
        return out
    m = re.search(r'<meta name="description" content="([^"]*)"', p["text"])
    d = html.unescape(m.group(1)) if m else ""
    t = re.search(r"<title>(.*?)</title>", p["text"], re.S)
    out["title"] = re.sub(r"\s+", " ", html.unescape(t.group(1))).strip() if t else ""
    price = re.search(r"한국 시장[^₩]*₩([\d,]+)", d)
    as_of = re.search(r"(20\d\d-\d\d-\d\d)\s*한국시간", d)
    dcode = re.search(r"·\s*([A-Z0-9\-/]+)\s*·", d)
    out.update({
        "ok": bool(price and dcode),
        "price_krw": int(price.group(1).replace(",", "")) if price else 0,
        "as_of": as_of.group(1) if as_of else "",
        "code": dcode.group(1) if dcode else "",
        "lang": "ja" if "일본어판" in d else ("ko" if "한국어판" in d else ""),
        "label": d[:120],
    })
    return out


# ---------------------------------------------------------------------------
# 후보 판정 — 국내·해외가 같은 판본으로 맞는지
# ---------------------------------------------------------------------------
def base_rarity(r: str) -> str:
    return (r or "").split("/")[0].strip()


def is_parallel(r: str) -> bool:
    return "/" in (r or "")


def split_rarity(kr_code: str) -> tuple[str, str, bool]:
    """TCGIndex 판본 코드 → (카드 코드, 레어도, 페러렐 여부).

    'ST30-012-SR' → ('ST30-012', 'SR', False) · 'OP01-001-L-P' → ('OP01-001', 'L', True)
    'TRC1-JP000' 처럼 끝이 숫자면 그대로 카드 코드다(유희왕).
    """
    m = re.match(r"^(.*-)([A-Z]{1,3})(-P)?$", kr_code or "")
    if not m:
        return kr_code, "", False
    return m.group(1).rstrip("-"), m.group(2), bool(m.group(3))


def jp_best(shop: str, query: str, code: str, rarity: str = "", parallel: bool = False) -> dict:
    base = SHOPS[shop]
    res = cardrush_items(base, query)
    want = norm(code)
    hits = []
    for it in res["items"]:
        if norm(it["code"]) != want:
            continue
        nm = it["name"]
        if any(w in nm for w in _GRADE_WORDS):
            continue
        if "パラレル" in nm and not parallel:
            continue
        if is_parallel(it["rarity"]) != parallel:
            continue
        if rarity and base_rarity(it["rarity"]) != base_rarity(rarity):
            continue
        if it["price_jpy"] <= 0 or it["stock"] <= 0:
            continue
        if it.get("condition") == "B":
            continue
        hits.append(it)
    hits.sort(key=lambda x: (x.get("condition") != "", x["price_jpy"]))
    return {"found": bool(hits), "best": hits[0] if hits else None,
            "candidates": len(hits), "status": res["status"]}


def probe_code(code: str, game: str, rarity: str = "") -> dict:
    """국내 판본들(일어판) → 해외(일본) 재고 가격. 같은 판본 코드끼리만 짝짓는다."""
    shop = {"pokemon": "cardrush_pokemon", "onepiece": "cardrush_op", "yugioh": "cardrush_jp"}.get(game, "cardrush_jp")
    pr = tcg_printings(code)
    out = {"code": code, "game": game, "shop": shop, "printings": [], "status": pr["status"]}
    seen = 0
    for href, label in pr["links"]:
        if "일어판" not in label and "일본어판" not in label:
            continue
        if any(w in label for w in ("한글판", "영문판", "개봉")):
            continue
        det = tcg_printing(href)
        seen += 1
        if not det["ok"] or det["lang"] != "ja":
            continue
        if norm(code) not in norm(det["code"]):
            continue
        if rarity and f" {rarity} " not in f" {label} ":
            continue
        base_code, suffix_rarity, parallel = split_rarity(det["code"])
        use_rarity = rarity or suffix_rarity
        jp = jp_best(shop, base_code, base_code, rarity=use_rarity, parallel=parallel)
        time.sleep(0.8)
        out["printings"].append({
            "label": label, "krCode": det["code"], "price_krw": det["price_krw"],
            "as_of": det["as_of"], "url": det["url"],
            "jp_found": jp["found"],
            "jp_price_jpy": jp["best"]["price_jpy"] if jp["best"] else 0,
            "jp_name": jp["best"]["name"] if jp["best"] else "",
            "jp_condition": jp["best"].get("condition", "") if jp["best"] else "",
            "jp_url": jp["best"]["url"] if jp["best"] else "",
        })
        if seen >= 6:
            break
    return out


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--game", default="onepiece", choices=["pokemon", "onepiece", "yugioh"])
    ap.add_argument("--terms", default="", help="카드명 검색어(쉼표)")
    ap.add_argument("--codes", default="", help="카드 코드(쉼표) — 바로 점검")
    ap.add_argument("--hosts", action="store_true", help="소스 응답만 확인")
    ap.add_argument("--limit", type=int, default=12, help="검색어당 볼 판본 수")
    args = ap.parse_args()

    if args.hosts:
        for k, base in SHOPS.items():
            r = fetch(base, timeout=30)
            print(f"{k:18s} {r['code']} {r['bytes']:>8,}B  {base}")
        r = fetch(TCGINDEX, timeout=30)
        print(f"{'tcgindex':18s} {r['code']} {r['bytes']:>8,}B  {TCGINDEX}")
        return 0

    codes = [c.strip() for c in args.codes.split(",") if c.strip()]
    if not codes:
        terms = [t.strip() for t in args.terms.split(",") if t.strip()]
        found: list[str] = []
        for term in terms:
            pr = tcg_printings(term)
            print(f"[search] {term}: {len(pr['links'])} 판본", flush=True)
            for _href, label in pr["links"][: args.limit]:
                m = re.search(r"\b([A-Z]{2,4}\d{1,2}-[A-Z]?\d{1,3})\b", label)
                if m and m.group(1) not in found:
                    found.append(m.group(1))
            time.sleep(0.8)
        codes = found
        print(f"[search] 코드 {len(codes)}개: {', '.join(codes)}", flush=True)

    for code in codes:
        res = probe_code(code, args.game)
        for p in res["printings"]:
            mark = "OK " if p["jp_found"] else "-- "
            print(f"{mark}{code:12s} {p['krCode']:16s} ₩{p['price_krw']:>9,} ¥{p['jp_price_jpy']:>8,} "
                  f"{p['label'][:58]}", flush=True)
        time.sleep(0.8)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
