#!/usr/bin/env python3
"""
global_sources.py — 해외직구 품목 시세 수집기
===============================================

2026-11-27 해외 데이터센터 IP(AWS us-west-2)에서 실제 응답을 확인한 소스만 담았다.
같은 점검을 `scripts/probe_global_sources.py`(전자기기·캠핑·레고)와
`scripts/probe_lux_sources.py`(명품·컨템포러리)로 언제든 다시 돌려 볼 수 있다.

해외(구매) 쪽
  · Shopify 공개 검색 API   /search/suggest.json  (브랜드 공식 스토어)
      www.snowpeak.com · www.nemoequipment.com · www.helinox.com · www.thermarest.com ·
      www.seatosummit.com · www.keychron.com · us.anker.com · www.baseus.com ·
      www.zojirushi.com · www.simplehuman.com · www.usagundamstore.com ·
      www.gundamplanet.com · www.ankerjapan.com(JP) · www.kinto.co.jp(JP)
    응답에 상품명·가격·상품 URL 이 들어 있고, 통화는 /cart.js 로 확인한다(USD/JPY).
  · Shopify 상품 단위 조회 — 명품·컨템포러리(2026-11-27 추가)
      /search/suggest.json 으로 상품을 찾은 뒤 /products/<handle>.json 에서 옵션별 SKU·재고·가격을 읽는다.
      SKU/상품 URL에 박힌 스타일 코드(품번)를 국내 매물과 대조하는 데 쓴다.
      amiparis.com(EUR) · www.isabelmarant.com(EUR) · www.thombrowne.com(USD) ·
      www.endclothing.com(GBP, 편집샵) · www.brownsfashion.com(USD, 편집샵) ·
      www.italist.com(USD) · www.slamjam.com(EUR) · www.apc.fr(EUR) · www.polene-paris.com(EUR) ·
      www.byfar.com(USD) · www.cultgaia.com(USD) · www.mansurgavriel.com(USD) · www.wandler.com(EUR) ·
      www.pinko.com(EUR) · www.rickowens.eu(EUR) · www.bode.com(USD) · www.toteme-studio.com(SEK) ·
      www.canadagoose.com(CAD) · kith.com(USD) · www.notre-shop.com(USD) · www.a-cold-wall.com(USD)
  · Brickset                  www.brickset.com  — 레고 세트 페이지의 공식 RRP(미국 소비자가)
  · 카드러쉬(일본)            www.cardrush-pokemon.jp · www.cardrush-op.jp · www.cardrush.jp
                              — 기념카드(포켓몬·원피스·유희왕)는 cards_scanner 담당

국내(판매) 쪽
  · 에누리 가격비교           www.enuri.com  — 검색 결과에 상품명(modelNo·모델명)·최저가·상품 URL 이
    JSON 으로 들어 있다. 다나와(차단)·네이버 쇼핑(418)·쿠팡/11번가/G마켓(403·520)이 모두 막힌
    해외 IP에서도 200 으로 응답하는 유일한 범용 가격비교 소스다. 명품·컨템포러리도 브랜드명+품번으로
    검색하면 스타일 코드가 상품명에 박힌 매물이 나온다(예: '아미 HKC361', '몽클레르 1A536').

쓰지 않는 소스(실측에서 막힘): 다나와(안내 페이지만), 네이버 쇼핑(418), 쿠팡·G마켓·SSG(403),
11번가(520), KREAM(500), 아마존 US/JP(로봇 차단), 라쿠텐·야후쇼핑(차단), LEGO 공식몰(403),
요도바시·비카메라(연결 실패), 하비서치·아미아미(403). 명품 쪽은 코치·랄프로렌·마이클코어스·
몽클레르·스톤아일랜드·질샌더·24S·루이비아로마·미스터포터·파페치(403), 토리버치·아크네·SSENSE·
HBX·마크제이콥스(Shopify 아님), Cettire(500), 플래널스(연결 실패), 골든구스(410)로 모두 빠졌다.
"""
from __future__ import annotations

import html
import json
import re
import time
import urllib.parse

from resell_sources import fetch

UA_HOSTS_CACHE: dict[str, str] = {}
_CATALOG_CACHE: dict[str, list[dict]] = {}
_LAST_CALL: dict[str, float] = {}


def _pace(host: str, min_interval: float = 1.2) -> None:
    """같은 호스트에 붙은 요청 간격을 띄운다(짧은 간격 반복 시 417·429 방지)."""
    last = _LAST_CALL.get(host, 0.0)
    wait = min_interval - (time.time() - last)
    if wait > 0:
        time.sleep(wait)
    _LAST_CALL[host] = time.time()


# ---------------------------------------------------------------------------
# 문자열 정규화 — 모델 코드 매칭용(공백·하이픈·대소문자 무시)
# ---------------------------------------------------------------------------
def norm(s: str) -> str:
    """비교용 정규화 — 공백·하이픈·괄호·기호를 지우고 대문자로. 한글·가나·한자는 그대로 둔다."""
    return re.sub(r"[\s\-_·/.,()\[\]{}'\"+~!@#$%^&*:;?|\\]", "", (s or "")).upper()


def _has_all(text: str, tokens: list[str]) -> bool:
    t = norm(text)
    return all(norm(tok) and norm(tok) in t for tok in tokens if tok)


def _has_none(text: str, tokens: list[str]) -> bool:
    t = norm(text)
    return not any(norm(tok) and norm(tok) in t for tok in tokens if tok)


# ---------------------------------------------------------------------------
# Shopify 공개 API
# ---------------------------------------------------------------------------
def shopify_currency(host: str) -> str:
    """스토어 통화(USD/JPY). /cart.js 의 currency 필드."""
    if host in UA_HOSTS_CACHE:
        return UA_HOSTS_CACHE[host]
    cur = ""
    r = fetch(f"https://{host}/cart.js", want_json=True, timeout=15)
    try:
        cur = str(json.loads(r["text"]).get("currency") or "")
    except Exception:
        cur = ""
    UA_HOSTS_CACHE[host] = cur
    return cur


def shopify_search(host: str, query: str, must: list[str] | None = None,
                   exclude: list[str] | None = None, limit: int = 10) -> dict:
    """브랜드 스토어 상품 검색. → {"found", "title", "price", "currency", "url", "status"}

    must 의 모든 토큰이 상품명에 들어간 첫 상품을 쓴다(모델명 매칭).
    """
    must = must or []
    exclude = exclude or []
    _pace(host)
    url = (f"https://{host}/search/suggest.json?q={urllib.parse.quote(query)}"
           f"&resources[type]=product&resources[limit]={limit}")
    r = fetch(url, want_json=True)
    status = {"source": f"{host}", "http": r["code"], "objects": 0, "error": r["error"][:80]}
    out = {"found": False, "title": "", "price": 0.0, "currency": "", "url": "", "status": status}
    if r["code"] != 200:
        return out
    try:
        d = json.loads(r["text"])
    except Exception:
        status["error"] = status["error"] or f"json_parse_fail bytes={r['bytes']}"
        return out
    prods = (((d.get("resources") or {}).get("results") or {}).get("products") or [])
    status["objects"] = len(prods)
    for p in prods:
        title = str(p.get("title") or "")
        price = float(p.get("price") or 0)
        if price <= 0:
            continue
        if not _has_all(title, must) or not _has_none(title, exclude):
            continue
        path = str(p.get("url") or "").split("?")[0]
        out.update({
            "found": True, "title": title, "price": price,
            "currency": shopify_currency(host),
            "url": f"https://{host}{path}" if path.startswith("/") else path,
        })
        return out
    return out


def shopify_lookup(host: str, query: str, must: list[str] | None = None,
                   exclude: list[str] | None = None) -> dict:
    """검색 결과 → 없으면 상품 JSON 전체에서 상품명 매칭(보조)."""
    must = must or [query]
    res = shopify_search(host, query, must, exclude)
    if res["found"]:
        return res
    alt = shopify_catalog_search(host, must, exclude)
    if alt["found"]:
        alt["status"]["error"] = alt["status"]["error"] or "suggest_miss→catalog"
        return alt
    if not alt["status"].get("objects"):
        # 검색 API 가 417(국가 미지정) 로 막히는 스토어가 있다 — 상품 JSON 으로 한 번 더.
        time.sleep(1.5)
        alt = shopify_catalog_search(host, must, exclude)
        if alt["found"]:
            alt["status"]["error"] = "suggest_blocked→catalog"
            return alt
    return res


# ---------------------------------------------------------------------------
# Shopify 상품 단위 조회 — 명품·컨템포러리 브랜드 공식몰/편집샵
# ---------------------------------------------------------------------------
def shopify_suggest(host: str, query: str, limit: int = 10) -> dict:
    """검색 suggest 결과 목록(가격·URL 포함). → {"products": [...], "status"}"""
    _pace(host)
    url = (f"https://{host}/search/suggest.json?q={urllib.parse.quote(query)}"
           f"&resources[type]=product&resources[limit]={limit}")
    r = fetch(url, want_json=True)
    status = {"source": f"{host}", "http": r["code"], "objects": 0, "error": r["error"][:80]}
    prods: list[dict] = []
    if r["code"] == 200:
        try:
            d = json.loads(r["text"])
            raw = (((d.get("resources") or {}).get("results") or {}).get("products") or [])
        except Exception:
            raw = []
            status["error"] = status["error"] or f"json_parse_fail bytes={r['bytes']}"
        for p in raw:
            path = str(p.get("url") or "").split("?")[0]
            handle = path.rstrip("/").split("/products/")[-1] if "/products/" in path else ""
            prods.append({
                "title": str(p.get("title") or ""),
                "price": float(p.get("price") or 0),
                "handle": handle,
                "url": f"https://{host}{path}" if path.startswith("/") else path,
            })
        status["objects"] = len(prods)
    return {"products": prods, "status": status}


def shopify_product(host: str, handle: str) -> dict:
    """상품 JSON(/products/<handle>.json) — 옵션별 SKU·가격·재고. → {"product": {...}, "status"}"""
    _pace(host)
    r = fetch(f"https://{host}/products/{handle}.json", want_json=True)
    status = {"source": f"{host}", "http": r["code"], "objects": 0, "error": r["error"][:80]}
    out: dict = {}
    if r["code"] == 200:
        try:
            p = (json.loads(r["text"]) or {}).get("product") or {}
        except Exception:
            p = {}
            status["error"] = status["error"] or f"json_parse_fail bytes={r['bytes']}"
        if p:
            variants = []
            for v in (p.get("variants") or []):
                price = float(v.get("price") or 0)
                if price <= 0:
                    continue
                variants.append({
                    "sku": str(v.get("sku") or "").strip(),
                    "price": price,
                    "available": bool(v.get("available", True)),
                    "compare_at": float(v.get("compare_at_price") or 0),
                })
            out = {"title": str(p.get("title") or ""), "variants": variants,
                   "handle": str(p.get("handle") or handle)}
            status["objects"] = len(variants)
    return {"product": out, "status": status}


def _pick_variant(variants: list[dict]) -> dict:
    """판매 중인 옵션 중 가장 싼 것. 전부 품절이면 전체 최저가를 쓴다(가격 참고용)."""
    live = [v for v in variants if v["available"]] or variants
    return sorted(live, key=lambda v: v["price"])[0] if live else {}


def shopify_style_lookup(host: str, query: str, must: list[str] | None = None,
                         exclude: list[str] | None = None, code: str = "") -> dict:
    """브랜드몰·편집샵에서 상품 하나를 찾아 실판매가·SKU·URL을 돌려준다.

    code 를 주면 상품 URL(handle)에 그 스타일 코드가 들어간 것을 먼저 고른다
    (예: Ami UKC368.018.151 → handle …-ukc368018151). 코드가 없으면 상품명 토큰으로 고른다.
    """
    must = must or []
    exclude = exclude or []
    sg = shopify_suggest(host, query)
    status = dict(sg["status"])
    out = {"found": False, "title": "", "price": 0.0, "currency": "", "url": "",
           "skus": [], "sku": "", "status": status}
    if status["http"] != 200:
        return out
    cands = [p for p in sg["products"]
             if p["price"] > 0 and _has_all(p["title"], must) and _has_none(p["title"], exclude)]
    if not cands:
        status["error"] = "no_title_match"
        return out
    if code:
        want = norm(code)
        coded = [p for p in cands if want and want in norm(p["handle"])]
        if coded:
            cands = coded
        else:
            status["error"] = "code_not_in_handle"
    cand = cands[0]
    detail = shopify_product(host, cand["handle"]) if cand["handle"] else {"product": {}, "status": status}
    prod = detail["product"]
    price = cand["price"]
    skus: list[str] = []
    if prod.get("variants"):
        best = _pick_variant(prod["variants"])
        if best:
            price = best["price"]
        skus = [v["sku"] for v in prod["variants"] if v["sku"]]
    out.update({
        "found": True,
        "title": prod.get("title") or cand["title"],
        "price": round(price, 2),
        "currency": shopify_currency(host),
        "url": cand["url"],
        "skus": skus,
        "sku": skus[0] if skus else "",
    })
    return out


def shopify_catalog(host: str) -> list[dict]:
    """스토어 상품 JSON(최대 250개)을 한 번만 받아 프로세스 안에서 재사용한다."""
    if host in _CATALOG_CACHE:
        return _CATALOG_CACHE[host]
    prods: list[dict] = []
    for attempt in range(2):
        _pace(host, 2.0 if attempt else 1.2)
        r = fetch(f"https://{host}/products.json?limit=250", want_json=True, timeout=45)
        if r["code"] == 200:
            try:
                prods = json.loads(r["text"]).get("products") or []
            except Exception:
                prods = []
            break
        time.sleep(2.0 * (attempt + 1))
    if prods:                     # 빈 결과는 캐시하지 않는다(다음 호출에서 다시 시도)
        _CATALOG_CACHE[host] = prods
    return prods


def shopify_catalog_search(host: str, must: list[str], exclude: list[str] | None = None) -> dict:
    """상품 JSON 전체에서 상품명 토큰이 모두 들어간 것 중 가장 싼 상품.

    검색 suggest 가 색인에서 놓치는 상품(예: Helinox Chair Two)을 건지는 보조 경로다.
    """
    exclude = exclude or []
    out = {"found": False, "title": "", "price": 0.0, "currency": "", "url": "",
           "status": {"source": host, "http": 200, "objects": 0, "error": ""}}
    prods = shopify_catalog(host)
    out["status"]["objects"] = len(prods)
    hits = []
    for p in prods:
        title = str(p.get("title") or "")
        if not _has_all(title, must) or not _has_none(title, exclude):
            continue
        prices = [float(v.get("price") or 0) for v in (p.get("variants") or [])]
        prices = [x for x in prices if x > 0]
        if not prices:
            continue
        hits.append({
            "title": title, "price": min(prices),
            "url": f"https://{host}/products/{p.get('handle')}",
        })
    if not hits:
        return out
    best = sorted(hits, key=lambda x: x["price"])[0]
    out.update({**best, "found": True, "currency": shopify_currency(host)})
    return out


# ---------------------------------------------------------------------------
# Brickset — 레고 공식 RRP(미국 소비자가)
# ---------------------------------------------------------------------------
_RRP_RE = re.compile(r"<dt>RRP</dt>\s*<dd>([^<]+)</dd>", re.S)


def brickset_rrp(set_no: str) -> dict:
    """세트 페이지의 RRP 에서 미국 소비자가(US$)를 읽는다. 예: '£169.99, $199.99, €199.99'."""
    url = f"https://brickset.com/sets/{set_no}"
    r = fetch(url, timeout=30)
    status = {"source": "www.brickset.com", "http": r["code"], "objects": 0, "error": r["error"][:80]}
    out = {"found": False, "title": "", "price": 0.0, "currency": "USD", "url": url, "status": status}
    if r["code"] != 200:
        return out
    text = r["text"]
    m = _RRP_RE.search(text)
    if not m:
        return out
    status["objects"] = 1
    usd = re.search(r"\$\s?([\d,]+(?:\.\d+)?)", html.unescape(m.group(1)))
    title = re.search(r"<h1>([^<]+)</h1>", text)
    if not usd:
        return out
    out.update({
        "found": True,
        "title": re.sub(r"\s+", " ", html.unescape(title.group(1))).strip() if title else set_no,
        "price": float(usd.group(1).replace(",", "")),
    })
    return out


# ---------------------------------------------------------------------------
# 에누리 가격비교 — 국내 최저가
# ---------------------------------------------------------------------------
_ENURI_PAT = re.compile(
    r'\\"link\\":\\"/catalog/(\d+)\\",\\"name\\":\\"(.*?)\\",\\"condiName\\":\\"(.*?)\\",'
    r'\\"priceInfo\\":\{\\"price\\":(\d+)')
_ENURI_PAT2 = re.compile(
    r'"link":"/catalog/(\d+)","name":"(.*?)","condiName":"(.*?)","priceInfo":\{"price":(\d+)')

ACCESSORY_WORDS = ("필름", "케이스", "커버", "보호", "호환", "강화유리", "파우치", "스트랩",
                   "거치대", "브라켓", "케이블", "어댑터", "리필", "교체용")


def enuri_search(query: str) -> dict:
    """에누리 통합검색. → {"items": [{model_no, name, price, url}], "status"}"""
    url = "https://www.enuri.com/search.jsp?keyword=" + urllib.parse.quote(query)
    _pace("www.enuri.com", 1.2)
    r = fetch(url, timeout=30)
    status = {"source": "www.enuri.com", "http": r["code"], "objects": 0, "error": r["error"][:80]}
    items: list[dict] = []
    if r["code"] != 200:
        return {"items": items, "status": status}
    raw = r["text"]
    pairs = _ENURI_PAT.findall(raw) or _ENURI_PAT2.findall(raw)
    for model_no, name, _cond, price in pairs:
        p = int(price)
        if p <= 0:
            continue
        items.append({
            "model_no": model_no,
            "name": re.sub(r"\s+", " ", html.unescape(name)).strip(),
            "price": p,
            "url": f"https://www.enuri.com/catalog/{model_no}",
        })
    status["objects"] = len(items)
    return {"items": items, "status": status}


def enuri_best(query: str, must: list[str], exclude: list[str] | None = None) -> dict:
    """모델명이 일치하는 국내 판매 항목들의 대표가(중앙값).

    · must 토큰이 모두 이름에 들어간 항목만 채택(모델 코드 매칭)
    · 액세서리(필름·케이스·호환…)·중복 상품은 제외
    · 이상치(중앙값의 1/2 미만·2배 초과)를 뺀 뒤 중앙값을 쓴다 — 최저가 하나에 끌려가지 않게
    """
    res = enuri_search(query)
    exclude = list(exclude or []) + list(ACCESSORY_WORDS)
    hits = [it for it in res["items"]
            if _has_all(it["name"], must) and _has_none(it["name"], exclude)]
    out = {"found": False, "price": 0, "name": "", "url": "", "n": 0, "min": 0, "max": 0,
           "status": res["status"]}
    if not hits:
        return out
    prices = sorted(it["price"] for it in hits)
    med_all = prices[len(prices) // 2]
    kept = [it for it in hits if med_all * 0.5 <= it["price"] <= med_all * 2.0] or hits
    kept.sort(key=lambda x: x["price"])
    # 짝수 개일 때는 낮은 쪽 중앙값을 쓴다 — 비싼 매물 하나에 끌려가지 않도록.
    best = kept[(len(kept) - 1) // 2]
    out.update({
        "found": True, "price": best["price"], "name": best["name"], "url": best["url"],
        "n": len(kept), "min": kept[0]["price"], "max": kept[-1]["price"],
    })
    return out


if __name__ == "__main__":  # 손으로 한 품목 확인
    import sys
    if len(sys.argv) < 3:
        print("usage: global_sources.py <host> <query> [must,comma]")
        raise SystemExit(2)
    must = (sys.argv[3].split(",") if len(sys.argv) > 3 else [])
    print(json.dumps(shopify_search(sys.argv[1], sys.argv[2], must), ensure_ascii=False, indent=1))
    time.sleep(0.5)
    print(json.dumps(enuri_best(sys.argv[2], must), ensure_ascii=False, indent=1))
