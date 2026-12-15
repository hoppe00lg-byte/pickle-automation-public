#!/usr/bin/env python3
"""
probe_resell_sources.py — 리셀 마진 스캐너용 시세 소스 생존 점검
================================================================

GitHub Actions(해외 데이터센터 IP)에서 실제로 조회되는 소스를 확정하기 위한 점검 스크립트.
각 소스에 1회씩만 요청하고(과도한 요청 금지), 응답 코드·본문 크기·파싱 결과를 표로 남긴다.

실행
  python3 scripts/probe_resell_sources.py            # 전체
  python3 scripts/probe_resell_sources.py --only amazon_us,kream

결과는 표준출력으로만 남긴다(파일 생성 없음).
"""
from __future__ import annotations

import argparse
import gzip
import io
import json
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import zlib

UA = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)
TIMEOUT = 25


def part(n: int) -> str:
    return f"{n // 1024}KB" if n >= 1024 else f"{n}B"


def fetch(url: str, headers: dict | None = None, want_json: bool = False) -> dict:
    """단일 GET. 압축 응답 해제. 예외는 결과 dict로 흡수한다."""
    h = {
        "User-Agent": UA,
        "Accept": "application/json, text/plain, */*" if want_json else
                  "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
        "Accept-Language": "ko-KR,ko;q=0.9,en-US;q=0.8,en;q=0.7,ja;q=0.6",
        "Accept-Encoding": "gzip, deflate",
        "Connection": "close",
    }
    if headers:
        h.update(headers)
    req = urllib.request.Request(url, headers=h)
    started = time.time()
    try:
        with urllib.request.urlopen(req, timeout=TIMEOUT) as resp:
            raw = resp.read()
            code = resp.status
            enc = (resp.headers.get("Content-Encoding") or "").lower()
            ctype = resp.headers.get("Content-Type", "")
    except urllib.error.HTTPError as e:
        raw = b""
        try:
            raw = e.read()
        except Exception:
            pass
        code = e.code
        enc = (e.headers.get("Content-Encoding") or "").lower() if e.headers else ""
        ctype = e.headers.get("Content-Type", "") if e.headers else ""
    except Exception as e:  # noqa: BLE001 - DNS/TLS/시간초과 모두 기록
        return {"code": 0, "ctype": "", "bytes": 0, "secs": round(time.time() - started, 2),
                "text": "", "error": f"{type(e).__name__}: {e}"[:180]}

    if enc == "gzip":
        try:
            raw = gzip.GzipFile(fileobj=io.BytesIO(raw)).read()
        except Exception:
            pass
    elif enc == "deflate":
        try:
            raw = zlib.decompress(raw, -zlib.MAX_WBITS)
        except Exception:
            pass
    return {"code": code, "ctype": ctype, "bytes": len(raw),
            "secs": round(time.time() - started, 2),
            "text": raw.decode("utf-8", "replace"), "error": ""}


def _nums(text: str, pattern: str, n: int = 3) -> list[str]:
    return [m.replace(",", "") for m in re.findall(pattern, text)[:n]]


# ---------------------------------------------------------------------------
# 소스별 점검기 — (ok, 상세) 반환
# ---------------------------------------------------------------------------
def amazon_search(domain: str, kw: str) -> tuple[bool, str]:
    q = urllib.parse.quote_plus(kw)
    r = fetch(f"https://www.{domain}/s?k={q}")
    asins = re.findall(r'data-asin="([A-Z0-9]{10})"', r["text"])
    prices = _nums(r["text"], r'a-price-whole">([\d,]+)')
    ok = r["code"] == 200 and len(asins) >= 3 and len(prices) >= 1
    return ok, f"http={r['code']} bytes={part(r['bytes'])} asins={len(asins)} prices={prices[:3]}"


def nike_feed(market: str, lang: str, channel: str, count: int = 5) -> tuple[bool, str]:
    url = ("https://api.nike.com/product_feed/threads/v2/"
           f"?filter=marketplace({market})&filter=language({lang})"
           f"&filter=channelId({channel})&count={count}")
    r = fetch(url, want_json=True)
    try:
        d = json.loads(r["text"])
        objs = d.get("objects") or []
        vals = []
        for o in objs:
            for pi in (o.get("productInfo") or []):
                for k, v in (pi.get("merchPrice") or {}).items():
                    vals.append(f"{k}:{v.get('currentPrice')}{v.get('currency')}")
                break
            if len(vals) >= 3:
                break
        return bool(objs), f"http={r['code']} objects={len(objs)} price={vals[:3]}"
    except Exception as e:  # noqa: BLE001
        return False, f"http={r['code']} parse_fail {type(e).__name__} {r['text'][:80]}"


def uniqlo_api(market_path: str, lang: str, kw: str, limit: int = 5) -> tuple[bool, str]:
    q = urllib.parse.quote(kw)
    url = f"https://www.uniqlo.com/{market_path}/api/commerce/v5/{lang}/products?q={q}&limit={limit}&offset=0"
    r = fetch(url, want_json=True)
    try:
        d = json.loads(r["text"])
        items = d.get("result", {}).get("items") or []
        sample = []
        for it in items[:3]:
            p = (it.get("prices") or {}).get("base") or {}
            sample.append(f"{it.get('productId')}={p.get('value')}{((p.get('currency') or {}).get('code'))}")
        return bool(items), f"http={r['code']} items={len(items)} {sample}"
    except Exception as e:  # noqa: BLE001
        return False, f"http={r['code']} parse_fail {type(e).__name__} bytes={part(r['bytes'])}"


def gu_api(kw: str) -> tuple[bool, str]:
    q = urllib.parse.quote(kw)
    url = f"https://www.gu-global.com/jp/api/commerce/v5/ja/products?q={q}&limit=5&offset=0"
    r = fetch(url, want_json=True)
    try:
        d = json.loads(r["text"])
        items = d.get("result", {}).get("items") or []
        sample = [f"{i.get('productId')}={(i.get('prices') or {}).get('base', {}).get('value')}"
                  for i in items[:3]]
        return bool(items), f"http={r['code']} items={len(items)} {sample}"
    except Exception as e:  # noqa: BLE001
        return False, f"http={r['code']} parse_fail {type(e).__name__}"


def kream_search(kw: str) -> tuple[bool, str]:
    """KREAM 웹 검색 API 후보 경로들을 차례로 점검한다."""
    tried = []
    q = urllib.parse.quote(kw)
    for path in (
        f"https://kream.co.kr/api/p/search?keyword={q}&page=1",
        f"https://kream.co.kr/api/v2/search/products?keyword={q}",
        f"https://kream.co.kr/api/p/products/search?keyword={q}&per_page=10",
    ):
        r = fetch(path, want_json=True, headers={"Referer": "https://kream.co.kr/"})
        tried.append(f"{r['code']}/{part(r['bytes'])}")
        if r["code"] == 200 and r["text"].strip().startswith("{"):
            try:
                d = json.loads(r["text"])
                return True, f"{path.split('/api')[1][:40]} keys={list(d)[:6]}"
            except Exception:
                pass
    r = fetch("https://kream.co.kr/", headers={"Accept": "text/html"})
    return False, f"tried={' '.join(tried)} home={r['code']}/{part(r['bytes'])}"


def naver_shopping(kw: str) -> tuple[bool, str]:
    q = urllib.parse.quote(kw)
    tried = []
    for url, want_json in (
        (f"https://search.shopping.naver.com/api/search/all?query={q}&start=1", True),
        (f"https://search.shopping.naver.com/search/all?query={q}", False),
        (f"https://search.naver.com/search.naver?where=shopping&query={q}", False),
    ):
        r = fetch(url, want_json=want_json)
        tried.append(f"{r['code']}/{part(r['bytes'])}")
        if r["code"] == 200 and len(r["text"]) > 5000:
            prices = _nums(r["text"], r'"price"\s*:\s*"?([\d,]{4,})')
            return bool(prices), f"ok {r['code']} prices={prices} {url.split('?')[0]}"
    return False, f"tried={' '.join(tried)}"


def musinsa(kw: str) -> tuple[bool, str]:
    q = urllib.parse.quote(kw)
    tried = []
    for url in (
        f"https://api.musinsa.com/api2/dp/v1/plp/goods?gf=A&sortCode=POPULAR&page=0&size=10&caller=SEARCH&keyword={q}&device=pc",
        f"https://api.musinsa.com/api2/dp/v1/plp/goods?caller=SEARCH&keyword={q}&page=0&size=10&sortCode=POPULAR&gf=A",
        f"https://www.musinsa.com/search/musinsa/integration?q={q}",
    ):
        r = fetch(url, want_json="api." in url)
        tried.append(f"{r['code']}/{part(r['bytes'])}")
        if r["code"] == 200 and len(r["text"]) > 3000:
            try:
                d = json.loads(r["text"])
                goods = (d.get("data") or {}).get("list") or []
                if goods:
                    return True, f"goods={len(goods)} first={goods[0].get('goodsName')} {goods[0].get('price')}"
            except Exception:
                prices = _nums(r["text"], r'"price"\s*:\s*"?([\d]{4,})')
                return bool(prices), f"html prices={prices}"
    return False, f"tried={' '.join(tried)}"


def simple_html(name: str, url: str, pattern: str) -> tuple[bool, str]:
    r = fetch(url)
    hits = re.findall(pattern, r["text"])[:3]
    return (r["code"] == 200 and bool(hits)), f"http={r['code']} bytes={part(r['bytes'])} hits={hits}"


def bunjang(kw: str) -> tuple[bool, str]:
    q = urllib.parse.quote(kw)
    tried = []
    for url in (
        f"https://api.bunjang.co.kr/api/1/find_v2.json?q={q}&order=score&n=5&page=0&req_ref=search",
        f"https://m.bunjang.co.kr/api/1/find_v2.json?q={q}&order=score&n=5&page=0&req_ref=search",
    ):
        r = fetch(url, want_json=True)
        tried.append(f"{r['code']}/{part(r['bytes'])}")
        if r["code"] == 200 and r["text"].strip().startswith("{"):
            try:
                d = json.loads(r["text"])
                lst = d.get("list") or []
                if lst:
                    return True, f"list={len(lst)} first={lst[0].get('name')}/{lst[0].get('price')}"
            except Exception:
                pass
    return False, f"tried={' '.join(tried)}"


def fx_erapi(_: str = "") -> tuple[bool, str]:
    r = fetch("https://open.er-api.com/v6/latest/USD", want_json=True)
    try:
        d = json.loads(r["text"])
        return d.get("result") == "success", \
            f"http={r['code']} USDKRW={d.get('rates', {}).get('KRW')} {d.get('time_last_update_utc', '')[:16]}"
    except Exception as e:  # noqa: BLE001
        return False, f"http={r['code']} parse_fail {e}"


def fx_frankfurter(_: str = "") -> tuple[bool, str]:
    r = fetch("https://api.frankfurter.app/latest?from=USD&to=KRW,JPY", want_json=True)
    try:
        d = json.loads(r["text"])
        return bool(d.get("rates")), f"http={r['code']} rates={d.get('rates')} date={d.get('date')}"
    except Exception as e:  # noqa: BLE001
        return False, f"http={r['code']} parse_fail {e}"


def fx_manana(_: str = "") -> tuple[bool, str]:
    r = fetch("https://api.manana.kr/exchange/rate/KRW/USD,JPY.json", want_json=True)
    try:
        d = json.loads(r["text"])
        return bool(d), f"http={r['code']} rows={len(d) if isinstance(d, list) else '-'}"
    except Exception as e:  # noqa: BLE001
        return False, f"http={r['code']} parse_fail {e}"


PROBES = [
    ("fx_open_er_api", "환율", fx_erapi),
    ("fx_frankfurter", "환율", fx_frankfurter),
    ("fx_manana", "환율", fx_manana),
    ("amazon_us", "해외-구매", lambda _: amazon_search("amazon.com", "nike dunk low")),
    ("amazon_jp", "해외-구매", lambda _: amazon_search("amazon.co.jp", "ナイキ スニーカー")),
    ("nike_us_feed", "해외-구매", lambda _: nike_feed("US", "en", "d9a5bc42-4b9c-4976-858a-f159cf99c647")),
    ("uniqlo_us", "해외-구매", lambda _: uniqlo_api("us/en", "en", "ultra light down")),
    ("uniqlo_jp", "해외-구매", lambda _: uniqlo_api("jp/ja", "ja", "ウルトラライトダウン")),
    ("gu_jp", "해외-구매", lambda _: gu_api("ニット")),
    ("rakuten_jp", "해외-구매", lambda _: simple_html(
        "rakuten", "https://search.rakuten.co.jp/search/mall/%E3%83%8A%E3%82%A4%E3%82%AD/",
        r'itemProp="price"[^>]*content="([\d.]+)"')),
    ("yahoo_shopping_jp", "해외-구매", lambda _: simple_html(
        "yahoo", "https://shopping.yahoo.co.jp/search?p=%E3%83%8A%E3%82%A4%E3%82%AD",
        r'"price"\s*:\s*"?([\d,]{4,})')),
    ("ebay_us", "해외-구매", lambda _: simple_html(
        "ebay", "https://www.ebay.com/sch/i.html?_nkw=nike+dunk",
        r'class="s-item__price">[^<]*?([\d,.]+)')),
    ("aliexpress", "해외-구매", lambda _: simple_html(
        "aliexpress", "https://www.aliexpress.com/w/wholesale-nike.html",
        r'"salePrice"[^}]{0,40}?([\d.]+)')),
    ("iherb", "해외-구매", lambda _: simple_html(
        "iherb", "https://www.iherb.com/search?kw=vitamin%20c", r'"price"\s*:\s*"?([\d.]+)')),
    ("kream", "국내-판매", lambda _: kream_search("나이키 덩크")),
    ("naver_shopping", "국내-판매", lambda _: naver_shopping("나이키 덩크")),
    ("musinsa", "국내-판매", lambda _: musinsa("나이키")),
    ("danawa", "국내-판매", lambda _: simple_html(
        "danawa", "https://search.danawa.com/dsearch.php?query=nike%20dunk", r'"price"\s*:\s*"?([\d,]{4,})')),
    ("danawa_home", "국내-판매", lambda _: simple_html(
        "danawa", "https://www.danawa.com/", r'<title>([^<]{1,40})')),
    ("11st", "국내-판매", lambda _: simple_html(
        "11st", "https://search.11st.co.kr/Search.tmall?kwd=%EB%82%98%EC%9D%B4%ED%82%A4",
        r'"finalPrice"\s*:\s*"?([\d]+)')),
    ("gmarket", "국내-판매", lambda _: simple_html(
        "gmarket", "https://www.gmarket.co.kr/n/search?keyword=%EB%82%98%EC%9D%B4%ED%82%A4",
        r'"price"\s*:\s*"?([\d]{4,})')),
    ("bunjang", "국내-판매", lambda _: bunjang("나이키")),
    ("zigzag", "국내-판매", lambda _: simple_html(
        "zigzag", "https://api.zigzag.kr/api/2/search?keyword=%EB%82%98%EC%9D%B4%ED%82%A4&page=1&limit=5",
        r'"price"\s*:\s*([\d]{4,})')),
    ("daum_shopping", "국내-판매", lambda _: simple_html(
        "daum", "https://search.daum.net/search?w=goods&q=%EB%82%98%EC%9D%B4%ED%82%A4",
        r'([\d,]{5,})원')),
]


# ---------------------------------------------------------------------------
# 2차 점검 후보 (구매처 확장·국내 대체)
# ---------------------------------------------------------------------------
def amazon_dp(asin: str) -> tuple[bool, str]:
    r = fetch(f"https://www.amazon.com/dp/{asin}")
    title = re.search(r'id="productTitle"[^>]*>([^<]{5,120})', r["text"])
    price = _nums(r["text"], r'a-price-whole">([\d,]+)', 1)
    ok = r["code"] == 200 and bool(title) and bool(price)
    return ok, f"http={r['code']} bytes={part(r['bytes'])} title={(title.group(1).strip()[:50] if title else 'None')} price={price}"


def amazon_dp_jp() -> tuple[bool, str]:
    r = fetch("https://www.amazon.co.jp/dp/B0BQ7XQZ5P")
    title = re.search(r'id="productTitle"[^>]*>([^<]{5,120})', r["text"])
    price = _nums(r["text"], r'a-price-whole">([\d,]+)', 1)
    ok = r["code"] == 200 and bool(title) and bool(price)
    return ok, f"http={r['code']} bytes={part(r['bytes'])} title={(title.group(1).strip()[:50] if title else 'None')} price={price}"


def nike_market(market: str, lang: str, count: int = 10) -> tuple[bool, str]:
    url = ("https://api.nike.com/product_feed/threads/v2/"
           f"?filter=marketplace({market})&filter=language({lang})"
           f"&filter=channelId(d9a5bc42-4b9c-4976-858a-f159cf99c647)&count={count}")
    r = fetch(url, want_json=True)
    try:
        d = json.loads(r["text"])
    except Exception:
        return False, f"http={r['code']} parse_fail bytes={part(r['bytes'])}"
    objs = d.get("objects") or []
    rows = []
    for o in objs:
        for pi in (o.get("productInfo") or []):
            mp = pi.get("merchPrice") or {}
            if isinstance(mp, dict):
                rows.append(f"{mp.get('styleColor')}:{mp.get('currentPrice')}{mp.get('currency')}")
            break
    return bool(rows), f"http={r['code']} objs={len(objs)} total={d.get('pages', {}).get('totalResources')} {rows[:3]}"


def asos(_: str = "") -> tuple[bool, str]:
    r = fetch("https://www.asos.com/api/product/search/v2/?q=nike%20dunk&store=COM&currency=USD&limit=10&channel=desktop-web",
              want_json=True)
    try:
        d = json.loads(r["text"])
        prods = d.get("products") or []
        sample = [f"{p.get('name')[:24]}={p.get('price', {}).get('current', {}).get('text')}" for p in prods[:3]]
        return bool(prods), f"http={r['code']} products={len(prods)} {sample}"
    except Exception as e:  # noqa: BLE001
        return False, f"http={r['code']} parse_fail {type(e).__name__} bytes={part(r['bytes'])}"


def adidas_api(kw: str = "ultraboost") -> tuple[bool, str]:
    tried = []
    for url in (f"https://www.adidas.com/api/search/product?query={kw}&sitePath=us",
                f"https://www.adidas.co.kr/api/search/product?query={kw}&sitePath=kr"):
        r = fetch(url, want_json=True)
        tried.append(f"{r['code']}/{part(r['bytes'])}")
        try:
            d = json.loads(r["text"])
            items = d.get("raw", {}).get("itemList", {}).get("items") or []
            if items:
                return True, f"{url.split('//')[1].split('/')[0]} items={len(items)} first={items[0].get('name')}"
        except Exception:
            pass
    return False, f"tried={' '.join(tried)}"


def shopify_products(host: str) -> tuple[bool, str]:
    r = fetch(f"https://{host}/products.json?limit=5", want_json=True)
    try:
        d = json.loads(r["text"])
        prods = d.get("products") or []
        sample = [f"{p.get('title')[:20]}/{p.get('variants', [{}])[0].get('price')}" for p in prods[:3]]
        return bool(prods), f"http={r['code']} products={len(prods)} {sample}"
    except Exception:
        return False, f"http={r['code']} bytes={part(r['bytes'])}"


def zozo(_: str = "") -> tuple[bool, str]:
    return simple_html("zozo", "https://zozo.jp/search/?p_keyv=%E3%83%8A%E3%82%A4%E3%82%AD", r'"price"\s*:\s*"?([\d]{4,})')


def qoo10jp(_: str = "") -> tuple[bool, str]:
    return simple_html("qoo10", "https://www.qoo10.jp/search/search_result?keyword=%E3%83%8A%E3%82%A4%E3%82%AD", r'([\d,]{4,})\s*円')


def coupang(_: str = "") -> tuple[bool, str]:
    return simple_html("coupang", "https://www.coupang.com/np/search?q=%EB%82%98%EC%9D%B4%ED%82%A4", r'([\d,]{4,})\uc6d0')


def ssg(_: str = "") -> tuple[bool, str]:
    return simple_html("ssg", "https://www.ssg.com/search.ssg?query=%EB%82%98%EC%9D%B4%ED%82%A4", r'([\d,]{4,})\uc6d0')


def lotteon(_: str = "") -> tuple[bool, str]:
    return simple_html("lotteon", "https://www.lotteon.com/search/search/search.ecn?render=search&q=%EB%82%98%EC%9D%B4%ED%82%A4", r'([\d,]{4,})\uc6d0')


def cm29(_: str = "") -> tuple[bool, str]:
    return simple_html("29cm", "https://www.29cm.co.kr/search?keyword=%EB%82%98%EC%9D%B4%ED%82%A4", r'([\d,]{4,})\uc6d0')


def musinsa_detail(_: str = "") -> tuple[bool, str]:
    r = fetch("https://www.musinsa.com/search/musinsa/integration?q=%EB%82%98%EC%9D%B4%ED%82%A4")
    names = re.findall(r'"goodsName"\s*:\s*"([^"]{3,60})"', r["text"])[:3]
    prices = _nums(r["text"], r'"price"\s*:\s*"?(\d{3,})')
    return (r["code"] == 200 and bool(names)), f"http={r['code']} names={names} prices={prices}"


PROBES2 = [
    ("amazon_us_dp", "해외-구매", lambda _: amazon_dp("B0DP2VXSPN")),
    ("amazon_jp_dp", "해외-구매", amazon_dp_jp),
    ("nike_us_catalog", "해외-구매", lambda _: nike_market("US", "en")),
    ("nike_kr_catalog", "해외-구매", lambda _: nike_market("KR", "ko")),
    ("asos_us", "해외-구매", asos),
    ("adidas_us_kr", "해외-구매", adidas_api),
    ("shopify_stussy", "해외-구매", lambda _: shopify_products("www.stussy.com")),
    ("shopify_bape", "해외-구매", lambda _: shopify_products("us.bape.com")),
    ("zozo_jp", "해외-구매", zozo),
    ("qoo10_jp", "해외-구매", qoo10jp),
    ("musinsa_names", "국내-판매", musinsa_detail),
    ("coupang", "국내-판매", coupang),
    ("ssg", "국내-판매", ssg),
    ("lotteon", "국내-판매", lotteon),
    ("29cm", "국내-판매", cm29),
]


def musinsa_dump(_: str = "") -> tuple[bool, str]:
    """Musinsa 검색 페이지 구조 진단 — 상품 객체 모양과 가격 위치를 본다."""
    out = []
    for q in ("IR0889-001", "나이키"):
        r = fetch(f"https://www.musinsa.com/search/musinsa/integration?q={urllib.parse.quote(q)}")
        t = r["text"]
        out.append(f"q={q} http={r['code']} bytes={part(r['bytes'])} next_data={'__NEXT_DATA__' in t} "
                   f"goodsName={t.count('goodsName')} price={t.count('price')} styleCode={t.count('styleNo')}")
        idx = t.find('goodsName')
        if idx > 0:
            out.append("  SNIP: " + re.sub(r"\s+", " ", t[max(0, idx - 300):idx + 500])[:760])
    return True, "\n".join(out)


def nike_kr_korean(_: str = "") -> tuple[bool, str]:
    CH = "d9a5bc42-4b9c-4976-858a-f159cf99c647"
    url = ("https://api.nike.com/product_feed/threads/v2"
           f"?filter=marketplace(KR)&filter=language(ko)&filter=channelId({CH})"
           f"&searchTerms={urllib.parse.quote('덩크 로우')}&count=5")
    r = fetch(url, want_json=True)
    try:
        d = json.loads(r["text"])
        objs = d.get("objects") or []
        rows = []
        for o in objs[:5]:
            for pi in (o.get("productInfo") or []):
                mp = pi.get("merchPrice") or {}
                mr = pi.get("merchProduct") or {}
                rows.append(f"{mr.get('styleColor')}:{mp.get('currentPrice')}")
                break
        return bool(objs), f"http={r['code']} objs={len(objs)} total={d.get('pages', {}).get('totalResources')} {rows[:4]}"
    except Exception:
        return False, f"http={r['code']} bytes={part(r['bytes'])}"


PROBES3 = [
    ("musinsa_dump", "진단", musinsa_dump),
    ("nike_kr_korean", "진단", nike_kr_korean),
]


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--only", default="", help="쉼표로 구분한 소스 이름만 점검")
    ap.add_argument("--sleep", type=float, default=1.5, help="소스 간 대기(초)")
    ap.add_argument("--round2", action="store_true", help="2차 점검 후보만")
    ap.add_argument("--round3", action="store_true", help="구조 진단")
    args = ap.parse_args()
    only = {s.strip() for s in args.only.split(",") if s.strip()}

    print(f"# 리셀 시세 소스 생존 점검 · python {sys.version.split()[0]}")
    print(f"# 시작 {time.strftime('%Y-%m-%d %H:%M:%S UTC', time.gmtime())}")
    print()
    rows = []
    selected = PROBES3 if args.round3 else (PROBES2 if args.round2 else PROBES)
    for name, group, fn in selected:
        if only and name not in only:
            continue
        try:
            ok, detail = fn(name)
        except Exception as e:  # noqa: BLE001
            ok, detail = False, f"probe_error {type(e).__name__}: {e}"[:160]
        rows.append((ok, name, group))
        print(f"[{'OK ' if ok else 'FAIL'}] {name:<20} ({group}) {detail}", flush=True)
        time.sleep(args.sleep)
    ok_n = sum(1 for r in rows if r[0])
    print()
    print(f"# 결과: {ok_n}/{len(rows)} 성공")
    for ok, name, group in rows:
        if ok:
            print(f"OK\t{group}\t{name}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
