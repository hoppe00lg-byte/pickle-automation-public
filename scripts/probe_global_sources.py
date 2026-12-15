#!/usr/bin/env python3
"""
probe_global_sources.py — 해외직구 품목(전자기기·캠핑·생활용품·레고/피규어) 시세 소스 생존 점검
================================================================================================

GitHub Actions(해외 데이터센터 IP)에서 실제로 조회되는 소스만 골라 쓰기 위한 점검 스크립트.
각 후보에 1회씩 요청하고 응답 코드·본문 크기·파싱 결과를 남긴다.

  python3 scripts/probe_global_sources.py              # 전체
  python3 scripts/probe_global_sources.py --only lego_api,shopify_snowpeak_us
  python3 scripts/probe_global_sources.py --group KR    # 해외 구매처 / KR 국내 시세만

결과는 표준출력으로만 남긴다(파일 생성 없음).
"""
from __future__ import annotations

import argparse
import json
import re
import sys
import time

from resell_sources import fetch


def part(n: int) -> str:
    return f"{n // 1024}KB" if n >= 1024 else f"{n}B"


def quiet(text: str, n: int = 140) -> str:
    return re.sub(r"\s+", " ", text)[:n]


# ---------------------------------------------------------------------------
# 해외(US/JP) 구매처 후보
# ---------------------------------------------------------------------------
def shopify(host: str, q: str) -> tuple[bool, str]:
    """Shopify 공개 API: 상품 JSON + 검색 suggest(가격·URL 포함)."""
    import urllib.parse
    r = fetch(f"https://{host}/search/suggest.json"
              f"?q={urllib.parse.quote(q)}&resources[type]=product&resources[limit]=5",
              want_json=True)
    hits = []
    try:
        d = json.loads(r["text"])
        prods = (((d.get("resources") or {}).get("results") or {}).get("products") or [])
        for p in prods[:3]:
            hits.append(f"{p.get('title', '')[:28]}={p.get('price')}{p.get('currency_code') or ''}")
        ok = r["code"] == 200 and bool(prods)
    except Exception:
        ok = False
    return ok, f"http={r['code']} bytes={part(r['bytes'])} {hits}"


def shopify_products(host: str, limit: int = 3) -> tuple[bool, str]:
    r = fetch(f"https://{host}/products.json?limit={limit}", want_json=True)
    try:
        d = json.loads(r["text"])
        prods = d.get("products") or []
        hits = [f"{(p.get('title') or '')[:26]}/{(p.get('variants') or [{}])[0].get('price')}" for p in prods[:3]]
        return bool(prods), f"http={r['code']} products={len(prods)} {hits}"
    except Exception:
        return False, f"http={r['code']} bytes={part(r['bytes'])}"


def lego_api(q: str) -> tuple[bool, str]:
    """LEGO 공식 검색 GraphQL(웹 클라이언트가 쓰는 공개 키)."""
    body = json.dumps({
        "query": ("query($q:String!,$first:Int!){productSearchV3(query:$q,first:$first){"
                  "total results{id name productCode availability{availableForSale} "
                  "price{formattedAmount amount}}}"),
        "variables": {"q": q, "first": 3},
    })
    r = fetch_post("https://www.lego.com/api/graphql", body, "https://www.lego.com/en-us")
    try:
        d = json.loads(r["text"])
        ps = (((d.get("data") or {}).get("productSearchV3") or {}).get("results") or [])
        sample = [f"{p.get('name', '')[:24]}/{p.get('productCode')}/{(p.get('price') or {}).get('formattedAmount')}" for p in ps[:3]]
        return bool(ps), f"http={r['code']} results={len(ps)} {sample}"
    except Exception:
        return False, f"http={r['code']} bytes={part(r['bytes'])} {quiet(r['text'], 80)}"


def fetch_post(url: str, body: str, referer: str = "", timeout: int = 25) -> dict:
    import gzip
    import io
    import urllib.error
    import urllib.request
    headers = {
        "User-Agent": ("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
                       "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"),
        "Accept": "application/json",
        "Content-Type": "application/json",
        "Accept-Encoding": "gzip",
        "Origin": "https://www.lego.com",
    }
    if referer:
        headers["Referer"] = referer
    req = urllib.request.Request(url, data=body.encode(), headers=headers, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw, code = resp.read(), resp.status
            enc = (resp.headers.get("Content-Encoding") or "").lower()
    except urllib.error.HTTPError as e:
        raw, code = (e.read() if e.fp else b""), e.code
        enc = (e.headers.get("Content-Encoding") or "").lower() if e.headers else ""
    except Exception as e:  # noqa: BLE001
        return {"code": 0, "bytes": 0, "text": "", "error": f"{type(e).__name__}: {e}"}
    if enc == "gzip":
        try:
            raw = gzip.GzipFile(fileobj=io.BytesIO(raw)).read()
        except Exception:
            pass
    return {"code": code, "bytes": len(raw), "text": raw.decode("utf-8", "replace"), "error": ""}


def simple(name: str, url: str, pattern: str) -> tuple[bool, str]:
    r = fetch(url)
    hits = re.findall(pattern, r["text"])[:3]
    return (r["code"] == 200 and bool(hits)), f"http={r['code']} bytes={part(r['bytes'])} hits={hits}"


def nintendo_jp_store(q: str) -> tuple[bool, str]:
    import urllib.parse
    r = fetch(f"https://store-jp.nintendo.com/products.json?limit=250", want_json=True)
    try:
        d = json.loads(r["text"])
        prods = d.get("products") or []
        hit = [p for p in prods if q.lower() in (p.get("title") or "").lower()][:3]
        sample = [f"{(p.get('title') or '')[:26]}/{(p.get('variants') or [{}])[0].get('price')}" for p in hit]
        return bool(prods), f"http={r['code']} products={len(prods)} hit={len(hit)} {sample}"
    except Exception:
        return False, f"http={r['code']} bytes={part(r['bytes'])}"


def kakaku(q: str) -> tuple[bool, str]:
    import urllib.parse
    r = fetch(f"https://kakaku.com/search_results/{urllib.parse.quote(q)}/")
    prices = re.findall(r"([\d,]{4,})円", r["text"])[:3]
    return (r["code"] == 200 and bool(prices)), f"http={r['code']} bytes={part(r['bytes'])} prices={prices}"


def yodobashi(q: str) -> tuple[bool, str]:
    import urllib.parse
    r = fetch(f"https://www.yodobashi.com/?word={urllib.parse.quote(q)}")
    prices = re.findall(r"([\d,]{4,})円", r["text"])[:3]
    return (r["code"] == 200 and bool(prices)), f"http={r['code']} bytes={part(r['bytes'])} prices={prices}"


# ---------------------------------------------------------------------------
# 국내(KR) 시세 후보
# ---------------------------------------------------------------------------
def danawa_product(pcode: str) -> tuple[bool, str]:
    """다나와 상품 페이지 — 최저가가 JSON 으로 박혀 있는지."""
    r = fetch(f"https://prod.danawa.com/info/?pcode={pcode}")
    prices = re.findall(r'"price"\s*:\s*"?([\d,]{4,})', r["text"])[:3]
    names = re.findall(r'<title>([^<]{2,80})</title>', r["text"])[:1]
    return (r["code"] == 200 and bool(prices)), f"http={r['code']} bytes={part(r['bytes'])} title={names} prices={prices}"


def danawa_search(q: str) -> tuple[bool, str]:
    import urllib.parse
    r = fetch(f"https://search.danawa.com/dsearch.php?query={urllib.parse.quote(q)}")
    pcodes = re.findall(r"pcode=(\d{6,})", r["text"])[:3]
    return (r["code"] == 200 and bool(pcodes)), f"http={r['code']} bytes={part(r['bytes'])} pcodes={pcodes}"


def enuri(q: str) -> tuple[bool, str]:
    import urllib.parse
    r = fetch(f"https://www.enuri.com/search.jsp?keyword={urllib.parse.quote(q)}")
    prices = re.findall(r"([\d,]{4,})원", r["text"])[:3]
    return (r["code"] == 200 and bool(prices)), f"http={r['code']} bytes={part(r['bytes'])} prices={prices}"


def samsung_kr(model: str) -> tuple[bool, str]:
    url = ("https://searchapi.samsung.com/v6/front/b2c/product/card/detail/global"
           f"?siteCode=kr&modelList={model}&modelCodeYN=N&priceYN=N&onlyRequest=true")
    r = fetch(url, want_json=True)
    try:
        d = json.loads(r["text"])
        cards = (((d.get("response") or {}).get("resultData") or {}).get("productList") or [])
        sample = [f"{(c.get('modelList') or [''])[0]}/{(c.get('price') or '')}" for c in cards[:3]]
        return bool(cards), f"http={r['code']} cards={len(cards)} {sample}"
    except Exception:
        return False, f"http={r['code']} bytes={part(r['bytes'])} {quiet(r['text'], 80)}"


def naver_api(q: str) -> tuple[bool, str]:
    """네이버 쇼핑 검색(웹) — 418/봇 차단 여부 재확인."""
    import urllib.parse
    r = fetch("https://openapi.naver.com/v1/search/shop.json?query=" + urllib.parse.quote(q) + "&display=3",
              want_json=True)
    return (r["code"] == 200), f"http={r['code']} bytes={part(r['bytes'])} {quiet(r['text'], 80)}"


def kream_product(q: str) -> tuple[bool, str]:
    import urllib.parse
    r = fetch("https://kream.co.kr/api/p/search?keyword=" + urllib.parse.quote(q) + "&page=1",
              want_json=True, headers={"Referer": "https://kream.co.kr/"})
    return (r["code"] == 200), f"http={r['code']} bytes={part(r['bytes'])} {quiet(r['text'], 80)}"


PROBES = [
    # --- 해외: Shopify 계열 브랜드 스토어 (제품 JSON·검색 suggest 가 열려 있으면 최적) ---
    ("shopify_snowpeak_us", "US", lambda: shopify("www.snowpeak.com", "titanium")),
    ("shopify_keychron_us", "US", lambda: shopify("www.keychron.com", "keychron q1")),
    ("shopify_hydroflask", "US", lambda: shopify("www.hydroflask.com", "wide mouth")),
    ("shopify_osprey", "US", lambda: shopify("www.osprey.com", "talon")),
    ("shopify_yeti", "US", lambda: shopify("www.yeti.com", "rambler")),
    ("shopify_gsi", "US", lambda: shopify("www.gsioutdoors.com", "pinnacle")),
    ("shopify_jetboil", "US", lambda: shopify("www.jetboil.com", "flash")),
    ("shopify_anker", "US", lambda: shopify("www.anker.com", "737")),
    ("shopify_insta360", "US", lambda: shopify("www.insta360.com", "x4")),
    ("shopify_dji", "US", lambda: shopify("store.dji.com", "mini 4")),
    ("shopify_nintendo_jp", "JP", lambda: shopify("store-jp.nintendo.com", "スイッチ")),
    ("products_nintendo_jp", "JP", lambda: nintendo_jp_store("スイッチ")),
    # --- 해외: 공식 API ---
    ("lego_api", "US", lambda: lego_api("10300")),
    ("target_redsky", "US", lambda: shopify("www.target.com", "lego")),
    ("nike_us_feed", "US", lambda: simple(
        "nike", "https://api.nike.com/product_feed/threads/v2?filter=marketplace(US)&filter=language(en)"
                "&filter=channelId(d9a5bc42-4b9c-4976-858a-f159cf99c647)&count=3", r'"currentPrice":([\d.]+)')),
    # --- 해외: 일본 가격비교·양판점 ---
    ("kakaku_jp", "JP", lambda: kakaku("ソニー WH-1000XM5")),
    ("yodobashi_jp", "JP", lambda: yodobashi("WH-1000XM5")),
    ("amazon_jp", "JP", lambda: simple(
        "amazon_jp", "https://www.amazon.co.jp/dp/B09VCLXBTM", r'a-price-whole">([\d,]+)')),
    ("rakuten_jp", "JP", lambda: simple(
        "rakuten", "https://search.rakuten.co.jp/search/mall/WH-1000XM5/", r'itemProp="price"[^>]*content="([\d.]+)"')),
    # --- 국내 ---
    ("danawa_product", "KR", lambda: danawa_product("81422112")),
    ("danawa_search", "KR", lambda: danawa_search("소니 WH-1000XM5")),
    ("enuri_kr", "KR", lambda: enuri("WH-1000XM5")),
    ("samsung_kr_api", "KR", lambda: samsung_kr("SM-S938NZKAKOR")),
    ("naver_shop_api", "KR", lambda: naver_api("WH-1000XM5")),
    ("kream_api", "KR", lambda: kream_product("레고")),
    ("lego_kr_site", "KR", lambda: simple(
        "lego_kr", "https://www.lego.com/ko-kr/search?q=10300", r'"formattedAmount":"([^"]+)"')),
    ("elevenst", "KR", lambda: simple(
        "11st", "https://search.11st.co.kr/Search.tmall?kwd=WH-1000XM5", r'"finalPrice"\s*:\s*"?([\d]+)')),
    ("coupang", "KR", lambda: simple(
        "coupang", "https://www.coupang.com/np/search?q=WH-1000XM5", r"([\d,]{4,})원")),
]


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--only", default="")
    ap.add_argument("--group", default="", help="US/JP/KR")
    ap.add_argument("--sleep", type=float, default=1.2)
    args = ap.parse_args()
    only = {s.strip() for s in args.only.split(",") if s.strip()}

    print(f"# 해외직구 품목 소스 점검 · {time.strftime('%Y-%m-%d %H:%M:%S UTC', time.gmtime())}")
    okn = tot = 0
    for name, group, fn in PROBES:
        if only and name not in only:
            continue
        if args.group and group != args.group:
            continue
        try:
            ok, detail = fn()
        except Exception as e:  # noqa: BLE001
            ok, detail = False, f"probe_error {type(e).__name__}: {e}"[:160]
        tot += 1
        okn += 1 if ok else 0
        print(f"[{'OK ' if ok else 'FAIL'}] {name:<22} ({group}) {detail}", flush=True)
        time.sleep(args.sleep)
    print(f"\n# {okn}/{tot} 성공")
    return 0


if __name__ == "__main__":
    sys.exit(main())
