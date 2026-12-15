#!/usr/bin/env python3
"""
cards_sources.py — 기념카드(TCG) 시세 수집기 · 포켓몬 · 원피스 · 유희왕
======================================================================

2026-11-28 해외 데이터센터 IP에서 실제 응답을 확인한 소스만 담았다.
`scripts/probe_cards_sources.py`로 언제든 다시 점검할 수 있다.

해외(일본) 구매가 — 카드러쉬(カードラッシュ) 그룹의 상품 목록 HTML
  · 포켓몬  www.cardrush-pokemon.jp   상품명 {201/165} + model_number(세트 코드)
  · 원피스  www.cardrush-op.jp        상품명 {OP01-001}
  · 유희왕  www.cardrush.jp           상품명 {QCCP-JP001} (본점)
  같은 카드가 상태별(〔状態A-〕〔状態B〕〔状態C〕)·감정품(PSA·BGS)·페러럴·英語版으로
  여러 줄에 나오므로, 코드가 같고 '기본 판본 + 재고 있음 + 상태 B·C 아님'인 줄만 쓴다.

국내(판매) 시세 — TCGIndex (tcgindex.org)
  카드 '판본' 단위 페이지에 한국 시장 KREAM 판매 등록가(최저)와 확인 날짜가 적혀 있다.
  같은 코드라도 판본이 다르면(페러럴·프로모·재판) 값이 몇 배 갈리므로, 판본 코드
  (예: SV2A201-165 · OP01-001-L-P · TRC1-JP000)가 **정확히 같은 페이지만** 쓴다.
  (일어판) 페이지와 (한글판)·(영문판) 페이지가 따로 있어 언어판을 섞지 않는다.

쓰지 않은 소스(실측에서 막힘·부적합)
  · 카드라보(c-labo-online.jp): 응답은 200이지만 인기 카드가 대부분 품절(在庫なし)이라 기준가로 부적합.
  · 遊々亭(401), 駿河屋(403), 카나벨(403), 트레토쿠(자바스크립트 렌더링),
    SNKRDUNK(클라이언트 렌더링), KREAM(해외 IP 500), TCGPlayer·eBay(봇 차단)
  · 매직 더 개더링: 국내 기준가를 주는 TCGIndex에 MTG 시장이 없어 마진 계산이 성립하지 않는다.
  · 스포츠 카드(Topps·Panini): 국내 기준가 소스가 없고 일본 카드샵도 싱글을 다루지 않는다.
"""
from __future__ import annotations

import html
import re
import urllib.parse

from resell_sources import fetch

SHOPS = {
    "pokemon": {"id": "cardrush_pokemon", "base": "https://www.cardrush-pokemon.jp",
                "label": "카드러쉬 포켓몬"},
    "onepiece": {"id": "cardrush_op", "base": "https://www.cardrush-op.jp",
                 "label": "카드러쉬 원피스"},
    "yugioh": {"id": "cardrush_jp", "base": "https://www.cardrush.jp",
               "label": "카드러쉬 본점(유희왕)"},
}
TCGINDEX = "https://tcgindex.org"

_COND_RE = re.compile(r"〔状態([A-Z0-9+\-]+)〕")
_RARITY_RE = re.compile(r"【([^】]{1,24})】")
_POKE_NUM_RE = re.compile(r"\{(\d+)/([^}]+)\}")
_CODE_RE = re.compile(r"\{([A-Z0-9]{2,8}(?:-[A-Z0-9]{1,6}){0,3})\}")
_PRINT_LINK_RE = re.compile(
    r'<a href="(/market/printings/[^"]+)" class="productCardLink|'
    r'<a href="(/market/printings/[^"]+)" class="marketProductCardLink" aria-label="([^"]+)"')
# 감정품·다른 언어판은 비교에서 뺀다(상태·언어판이 다르면 값이 몇 배 갈린다).
_GRADE_WORDS = ("PSA", "BGS", "ARS", "CGC", "鑑定", "鑑定済")
_OTHER_LANG = ("英語", "アジア", "韓国語", "中国語")


def norm(s: str) -> str:
    """코드 비교용 정규화 — 기호·공백을 지우고, 숫자 구간의 앞자리 0을 없앤다.

    카드러쉬는 {090/066}처럼 0을 붙여 쓰고 TCGIndex는 SV5A90-66처럼 쓰는 경우가 있어
    숫자 구간을 정수로 바꿔 비교한다.
    """
    t = re.sub(r"\d+", lambda m: str(int(m.group())), s or "")
    return re.sub(r"[^A-Z0-9]", "", t.upper())


def split_rarity(kr_code: str) -> tuple[str, str, bool]:
    """TCGIndex 판본 코드 → (카드 코드, 레어도, 페러럴 여부).

    'ST30-012-SR' → ('ST30-012', 'SR', False) · 'OP01-001-L-P' → ('OP01-001', 'L', True)
    'TRC1-JP000' 처럼 끝이 숫자면 그대로 카드 코드다.
    """
    m = re.match(r"^(.*-)([A-Z]{1,3})(-P)?$", kr_code or "")
    if not m:
        return kr_code, "", False
    return m.group(1).rstrip("-"), m.group(2), bool(m.group(3))


# ---------------------------------------------------------------------------
# 해외(일본) 구매가
# ---------------------------------------------------------------------------
def shop_items(shop_id: str, query: str, pages: int = 2) -> dict:
    """카드러쉬 상품 목록 한 검색어 → 카드 단위 목록(가격·재고·상태·코드)."""
    base = next(v["base"] for v in SHOPS.values() if v["id"] == shop_id)
    items: list[dict] = []
    status = {"source": base.replace("https://", ""), "http": 0, "objects": 0, "error": ""}
    for page in range(1, max(1, pages) + 1):
        url = f"{base}/product-list?keyword={urllib.parse.quote(query)}"
        if page > 1:
            url += f"&page={page}"
        r = fetch(url, timeout=30)
        status["http"] = r["code"] or status["http"]
        if r["code"] != 200:
            status["error"] = (r["error"] or f"http={r['code']}")[:80]
            break
        blocks = re.findall(r'<div class="item_data" data-product-id="(\d+)">(.*?)</li>',
                            r["text"], re.S)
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
            mcode = _CODE_RE.search(name)
            code = ""
            if mcode and not mcode.group(1).startswith("-"):
                code = mcode.group(1)                       # OP01-001 · QCCP-JP001
            elif num:
                code = f"{set_code} {num.group(1)}/{num.group(2)}"   # SV2a 201/165
            items.append({
                "id": pid, "name": name, "code": code, "set_code": set_code,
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


def jp_lookup(game: str, query: str, code: str, rarity: str = "",
              parallel: bool = False, pages: int = 2) -> dict:
    """같은 카드(코드+기본 판본) 중 가장 싼 '재고 있는' 가격.

    반환: found, price_jpy, condition, stock, name, url, candidates, status
    """
    shop = SHOPS.get(game) or SHOPS["pokemon"]
    res = shop_items(shop["id"], query, pages=pages)
    want = norm(code)
    hits: list[dict] = []
    cheap_all: list[dict] = []
    for it in res["items"]:
        if norm(it["code"]) != want:
            continue
        if any(w in it["name"] for w in _GRADE_WORDS) or any(w in it["name"] for w in _OTHER_LANG):
            continue
        if it["price_jpy"] <= 0 or it["stock"] <= 0:
            continue
        if it["condition"] in ("B", "C"):
            continue
        if ("/" in it["rarity"]) != parallel:
            continue
        if rarity and it["rarity"].split("/")[0] != rarity:
            continue
        if "パラレル" in it["name"] and not parallel:
            continue
        hits.append(it)
        cheap_all.append(it)
    out = {"found": bool(hits), "price_jpy": 0, "condition": "", "stock": 0, "name": "", "url": "",
           "candidates": len(hits), "status": res["status"],
           "price_cheap_jpy": min((x["price_jpy"] for x in cheap_all), default=0)}
    if not hits:
        return out
    # 상태 표기 없음 → A- → 그 외 순으로, 같은 조건이면 싼 것.
    hits.sort(key=lambda x: (x["condition"] != "", x["condition"] not in ("A-",), x["price_jpy"]))
    best = hits[0]
    out.update({"price_jpy": best["price_jpy"], "condition": best["condition"],
                "stock": best["stock"], "name": best["name"], "url": best["url"]})
    return out


# ---------------------------------------------------------------------------
# 국내 시세 — TCGIndex 판본 페이지
# ---------------------------------------------------------------------------
def kr_printings(query: str) -> dict:
    r = fetch(f"{TCGINDEX}/search?q={urllib.parse.quote(query)}")
    status = {"source": "tcgindex.org", "http": r["code"], "objects": 0, "error": (r["error"] or "")[:80]}
    links: list[tuple[str, str]] = []
    for m in _PRINT_LINK_RE.finditer(r["text"]):
        href = m.group(1) or m.group(2)
        label = html.unescape(m.group(3) or "")
        links.append((href, label))
    status["objects"] = len(links)
    return {"links": links, "status": status}


def kr_printing(href: str) -> dict:
    p = fetch(f"{TCGINDEX}{href}")
    out = {"ok": False, "price_krw": 0, "as_of": "", "code": "", "lang": "", "url": f"{TCGINDEX}{href}"}
    if p["code"] != 200:
        return out
    m = re.search(r'<meta name="description" content="([^"]*)"', p["text"])
    d = html.unescape(m.group(1)) if m else ""
    price = re.search(r"한국 시장[^₩]*₩([\d,]+)", d)
    as_of = re.search(r"(20\d\d-\d\d-\d\d)\s*한국시간", d)
    dcode = re.search(r"·\s*([A-Z0-9\-/]+)\s*·", d)
    out.update({
        "ok": bool(price and dcode),
        "price_krw": int(price.group(1).replace(",", "")) if price else 0,
        "as_of": as_of.group(1) if as_of else "",
        "code": dcode.group(1) if dcode else "",
        "lang": "ja" if "일본어판" in d else ("ko" if "한국어판" in d else ("en" if "영어판" in d else "")),
    })
    return out


def kr_lookup(query: str, kr_code: str, max_pages: int = 5) -> dict:
    """판본 코드가 정확히 같은 (일어판) 페이지에서 KREAM 판매 등록가(최저)와 확인 날짜를 읽는다."""
    res = kr_printings(query)
    status = dict(res["status"])
    out = {"found": False, "price_krw": 0, "as_of": "", "printing": "", "url": "",
           "status": status, "candidates": 0}
    want = norm(kr_code)
    checked = 0
    for href, label in res["links"]:
        if "일어판" not in label and "일본어판" not in label:
            continue
        checked += 1
        out["candidates"] = checked
        det = kr_printing(href)
        if not det["ok"] or det["lang"] != "ja":
            continue
        if norm(det["code"]) != want:
            continue
        out.update({"found": True, "price_krw": det["price_krw"], "as_of": det["as_of"],
                    "printing": det["code"], "url": det["url"]})
        return out
        # 같은 판본 코드가 여러 상품(재판·프로모)일 수 있어 첫 일치만 쓰지 않고
        # 호출 쪽에서 날짜·가격을 확인한다.
    return out
