#!/usr/bin/env python3
"""
resell_sources.py — 실제 조회가 확인된 시세 소스 수집기
======================================================

2026-11-26 GitHub Actions(해외 데이터센터 IP) 실측으로 확정한 소스만 담았다.
  · Nike 공식 상품 피드(미국/한국)  api.nike.com  — 검색어(searchTerms) 지원, 상품코드(styleColor) 동일
  · 무신사 검색(국내 실판매가)       www.musinsa.com — 상품명에 브랜드 상품코드가 포함됨

차단이 확인되어 쓰지 않는 소스(참고): KREAM(API 500), 네이버 쇼핑(418/JS 렌더링),
다나와(리다이렉트), 11번가(520), G마켓·쿠팡·SSG·올리브영(403), 아마존 US(503)·JP(로봇 차단),
이베이(403), 라쿠텐(차단), 야후쇼핑JP(500), 유니클로 US/JP(Akamai 404), ASOS·아디다스(403).
"""
from __future__ import annotations

import gzip
import io
import json
import re
import time
import urllib.error
import urllib.parse
import urllib.request
import zlib

UA = ("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36")
NIKE_CHANNEL = "d9a5bc42-4b9c-4976-858a-f159cf99c647"


# ---------------------------------------------------------------------------
# HTTP
# ---------------------------------------------------------------------------
def fetch(url: str, *, want_json: bool = False, timeout: int = 25,
          headers: dict | None = None, retries: int = 2,
          data: bytes | None = None, method: str | None = None) -> dict:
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

    last = {"code": 0, "text": "", "bytes": 0, "error": "not_called", "secs": 0.0}
    for attempt in range(retries + 1):
        started = time.time()
        try:
            req = urllib.request.Request(url, data=data, headers=h,
                                         method=method or ("POST" if data is not None else None))
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                raw = resp.read()
                enc = (resp.headers.get("Content-Encoding") or "").lower()
                code = resp.status
        except urllib.error.HTTPError as e:
            try:
                raw = e.read()
            except Exception:
                raw = b""
            enc = (e.headers.get("Content-Encoding") or "").lower() if e.headers else ""
            code = e.code
        except Exception as e:  # noqa: BLE001
            last = {"code": 0, "text": "", "bytes": 0, "secs": round(time.time() - started, 2),
                    "error": f"{type(e).__name__}: {e}"[:160]}
            if attempt < retries:
                time.sleep(1.5 * (attempt + 1))
                continue
            return last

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
        text = raw.decode("utf-8", "replace")
        last = {"code": code, "text": text, "bytes": len(raw),
                "secs": round(time.time() - started, 2), "error": ""}

        # 429/5xx만 재시도(그 외 4xx는 즉시 반환)
        if code == 429 or 500 <= code < 600:
            if attempt < retries:
                time.sleep(2.0 * (attempt + 1))
                continue
        return last
    return last


# ---------------------------------------------------------------------------
# Nike 공식 피드
# ---------------------------------------------------------------------------
def nike_search(term: str, market: str = "US", count: int = 30, pages: int = 1) -> dict:
    """Nike 공식 상품 피드 검색. → {"products": [...], "status": {...}}

    상품 dict: styleColor, name, subtitle, price, currency, productType, status, url, margin?
    """
    lang = "en" if market == "US" else "ko"
    out: list[dict] = []
    status = {"source": f"api.nike.com/{market}", "http": 0, "objects": 0, "error": ""}
    anchor = ""
    for _ in range(max(1, pages)):
        url = ("https://api.nike.com/product_feed/threads/v2"
               f"?filter=marketplace({market})&filter=language({lang})"
               f"&filter=channelId({NIKE_CHANNEL})"
               f"&searchTerms={urllib.parse.quote(term)}&count={count}")
        if anchor:
            url += f"&anchor={urllib.parse.quote(anchor)}"
        r = fetch(url, want_json=True)
        status["http"] = r["code"]
        if r["error"]:
            status["error"] = r["error"]
            break
        try:
            d = json.loads(r["text"])
        except Exception:
            status["error"] = f"json_parse_fail bytes={r['bytes']}"
            break

        objs = d.get("objects") or []
        status["objects"] += len(objs)
        for o in objs:
            for pi in (o.get("productInfo") or []):
                mp = pi.get("merchPrice") or {}
                mr = pi.get("merchProduct") or {}
                pc = pi.get("productContent") or {}
                sku = mr.get("styleColor")
                if not sku:
                    continue
                if not mp.get("currentPrice"):
                    continue
                availability = pi.get("availability") or {}
                out.append({
                    "styleColor": sku,
                    "name": (pc.get("title") or mr.get("labelName") or "").strip(),
                    "label": (mr.get("labelName") or "").strip(),
                    "subtitle": (pc.get("subtitle") or "").strip(),
                    "price": float(mp.get("currentPrice") or 0),
                    "full_price": float(mp.get("fullPrice") or 0),
                    "currency": mp.get("currency") or ("USD" if market == "US" else "KRW"),
                    "product_type": (mr.get("productType") or "").upper(),
                    "status": (mr.get("status") or "").upper(),
                    "available": bool(availability.get("available")),
                    "url": f"https://www.nike.com/{market.lower()}/t/{sku}",
                })
                break
        nxt = (d.get("pages") or {}).get("next") or ""
        m = re.search(r"anchor=([^&]+)", nxt)
        anchor = m.group(1) if m else ""
        if not anchor:
            break
        time.sleep(1.0)
    return {"products": out, "status": status}


# ---------------------------------------------------------------------------
# 무신사 검색(국내 실판매가)
# ---------------------------------------------------------------------------
_STYLE_CODE_RE = re.compile(r"\b([A-Z]{1,4}\d{3,5}-\d{2,4})\b")


def musinsa_search(query: str, limit: int = 20) -> dict:
    """무신사 통합검색. → {"items": [...], "status": {...}}

    items: name, price, style_codes, url
    """
    url = ("https://www.musinsa.com/search/musinsa/integration"
           f"?q={urllib.parse.quote(query)}")
    r = fetch(url, headers={"Referer": "https://www.musinsa.com/"})
    status = {"source": "www.musinsa.com", "http": r["code"], "items": 0, "error": r["error"]}
    if r["code"] != 200 or not r["text"]:
        status["error"] = status["error"] or f"http={r['code']} bytes={r['bytes']}"
        return {"items": [], "status": status}

    text = r["text"]
    items: list[dict] = []

    # 1) Next.js 데이터(__NEXT_DATA__)가 있으면 그 안의 상품 목록을 우선 사용
    m = re.search(r'<script id="__NEXT_DATA__" type="application/json">(.*?)</script>', text, re.S)
    if m:
        try:
            data = json.loads(m.group(1))
            items = _walk_musinsa(data)
        except Exception:
            items = []

    # 2) 폴백: 페이지에 박힌 goodsName/price 쌍을 순서대로 짝지어 읽는다
    if not items:
        names = re.findall(r'"goodsName"\s*:\s*"((?:[^"\\]|\\.)*)"', text)
        prices = re.findall(r'"price"\s*:\s*(\d{3,9})', text)
        goods_nos = re.findall(r'"goodsNo"\s*:\s*"?(\d{5,10})"?', text)
        for i, name in enumerate(names[:limit]):
            name = name.encode().decode("unicode_escape", "ignore") if "\\u" in name else name
            price = int(prices[i]) if i < len(prices) else 0
            gno = goods_nos[i] if i < len(goods_nos) else ""
            items.append({
                "name": name.strip(),
                "price": price,
                "style_codes": _STYLE_CODE_RE.findall(name.upper()),
                "url": f"https://www.musinsa.com/app/goods/{gno}" if gno else "https://www.musinsa.com/",
            })

    status["items"] = len(items)
    return {"items": items[:limit], "status": status}


def _walk_musinsa(node, out: list[dict] | None = None, depth: int = 0) -> list[dict]:
    """__NEXT_DATA__ 안에서 goodsName/price 를 가진 객체를 찾아 모은다."""
    out = out if out is not None else []
    if depth > 12 or len(out) >= 40:
        return out
    if isinstance(node, dict):
        name = node.get("goodsName") or node.get("goods_name") or node.get("name")
        price = node.get("price") or node.get("finalPrice") or node.get("salePrice")
        if isinstance(name, str) and isinstance(price, (int, float)) and len(name) > 2:
            gno = node.get("goodsNo") or node.get("goods_no") or node.get("id") or ""
            out.append({
                "name": name.strip(),
                "price": int(price),
                "style_codes": _STYLE_CODE_RE.findall(name.upper()),
                "url": f"https://www.musinsa.com/app/goods/{gno}" if gno else "https://www.musinsa.com/",
            })
        for v in node.values():
            _walk_musinsa(v, out, depth + 1)
    elif isinstance(node, list):
        for v in node:
            _walk_musinsa(v, out, depth + 1)
    return out


def musinsa_price_for_code(style_code: str) -> dict | None:
    """무신사에서 해당 상품코드가 상품명에 들어간 판매 항목 중 최저가."""
    res = musinsa_search(style_code, limit=20)
    code = style_code.upper()
    hits = [it for it in res["items"] if code in [c.upper() for c in it["style_codes"]] and it["price"] > 0]
    if not hits:
        return None
    best = min(hits, key=lambda x: x["price"])
    return {"price": best["price"], "name": best["name"], "url": best["url"],
            "status": res["status"]}
