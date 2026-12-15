#!/usr/bin/env python3
"""
ja_sources.py — 일본 현지 시세 수집기 (SNKRDUNK · 価格.com · Yahoo!オークション)
================================================================================

2026-11-28 해외 데이터센터 IP(미국 오리건)에서 실제 응답을 확인한 소스만 담았다.
`analysis/해외-리셀-시세-소스-접속테스트-2026-11-28.md` 의 실측 결과를 코드로 옮긴 것.

  · SNKRDUNK   snkrdunk.com/search?keywords=…  — 검색 결과 타일의 aria-label 에
               "상품명 - ¥최저가" 가 들어 있고 링크는 /products/{스타일코드}·/apparels/{id}.
               스니커·명품(아패럴)·트레이딩카드(세트코드·레어도까지 표기)를 모두 덮는다.
               상세 페이지는 클라이언트 렌더링이라 가격은 타일에서만 얻는다.
  · 価格.com     kakaku.com/search_results/?query=<Shift_JIS 퍼센트 인코딩>
               — UTF-8 일본어로 넘기면 404. 상품 타일에 최저가(¥…)와 취급 점포 수가 있다.
  · Yahoo!オークション  auctions.yahoo.co.jp/search/search?p=…
               — __NEXT_DATA__ JSON 에 title·price(현재가)·endTime 이 있다.
               로봇 예절상 /search/ 만 쓴다. /closedsearch/(낙찰 이력)는 robots.txt Disallow.

요청 간격은 호출 쪽에서 1.0초 이상 둔다(각 함수가 _pace 로 같은 호스트 연속 요청을 강제 지연).
"""
from __future__ import annotations

import gzip
import html
import io
import json
import re
import time
import urllib.error
import urllib.parse
import urllib.request

UA = ("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36")

_last_hit: dict[str, float] = {}
MIN_GAP = 1.1          # 같은 호스트 연속 요청 최소 간격(초)


# ---------------------------------------------------------------------------
# HTTP
# ---------------------------------------------------------------------------
def _pace(url: str) -> None:
    host = urllib.parse.urlsplit(url).netloc
    prev = _last_hit.get(host) or 0.0
    gap = time.time() - prev
    if gap < MIN_GAP:
        time.sleep(MIN_GAP - gap)
    _last_hit[host] = time.time()


def fetch(url: str, *, timeout: int = 30, retries: int = 2,
          headers: dict | None = None) -> dict:
    """텍스트 응답. 문자셋은 Content-Type 의 charset 을 따른다(価格.com 은 Shift_JIS)."""
    h = {
        "User-Agent": UA,
        "Accept": "text/html,application/xhtml+xml,application/json;q=0.9,*/*;q=0.8",
        "Accept-Language": "ja,en-US;q=0.8,en;q=0.6",
        "Accept-Encoding": "gzip, deflate",
        "Connection": "close",
    }
    if headers:
        h.update(headers)

    last = {"code": 0, "text": "", "bytes": 0, "error": "not_called"}
    for attempt in range(retries + 1):
        _pace(url)
        try:
            req = urllib.request.Request(url, headers=h)
            with urllib.request.urlopen(req, timeout=timeout) as r:
                raw = r.read()
                enc = (r.headers.get("Content-Encoding") or "").lower()
                code = r.status
                ctype = r.headers.get("Content-Type") or ""
        except urllib.error.HTTPError as e:
            try:
                raw = e.read()
            except Exception:
                raw = b""
            enc = (e.headers.get("Content-Encoding") or "").lower() if e.headers else ""
            code = e.code
            ctype = (e.headers.get("Content-Type") if e.headers else "") or ""
        except Exception as e:  # noqa: BLE001
            last = {"code": 0, "text": "", "bytes": 0,
                    "error": f"{type(e).__name__}: {e}"[:140]}
            if attempt < retries:
                time.sleep(1.5 * (attempt + 1))
                continue
            return last

        if enc == "gzip":
            try:
                raw = gzip.GzipFile(fileobj=io.BytesIO(raw)).read()
            except Exception:
                pass
        charset = "utf-8"
        m = re.search(r"charset=([\w-]+)", ctype, re.I)
        if m:
            charset = m.group(1).lower()
            if charset in ("shift_jis", "shift-jis", "sjis", "x-sjis", "windows-31j", "cp932"):
                charset = "cp932"
        text = raw.decode(charset, "replace")
        last = {"code": code, "text": text, "bytes": len(raw), "error": ""}
        if code == 429 or 500 <= code < 600:
            if attempt < retries:
                time.sleep(2.0 * (attempt + 1))
                continue
        return last
    return last


def yen(s: str) -> int:
    """'¥16,100〜' · '16,100' · '￥3,280' → 16100"""
    m = re.search(r"([\d,]+)", s or "")
    return int(m.group(1).replace(",", "")) if m else 0


def norm(s: str) -> str:
    """비교용 정규화 — 공백·기호·전각 차이를 지우고 영숫자·일본어만 남긴다."""
    t = (s or "").replace("　", " ")
    t = re.sub(r"[\s\u3000]", "", t)
    return re.sub(r"[^0-9A-Za-z\u3040-\u30ff\u4e00-\u9fff]", "", t).upper()


# ---------------------------------------------------------------------------
# SNKRDUNK
# ---------------------------------------------------------------------------
TILE_RE = re.compile(
    r'<a href="https://snkrdunk\.com/([^"]+)" class="[^"]*productTile" aria-label="([^"]*)"')


def snkr_search(query: str, *, limit: int = 60) -> dict:
    """SNKRDUNK 검색 → {"tiles": [...], "status": {...}}

    tile: {path, title, price_jpy, used, product_id}
      · /products/{스타일코드}      스니커
      · /apparels/{id}             아패럴·트레이딩카드
      · …/used/{id}                중고 매물(별도 타일) — 기본적으로 쓰지 않는다
    """
    url = "https://snkrdunk.com/search?keywords=" + urllib.parse.quote(query)
    r = fetch(url)
    status = {"source": "snkrdunk.com", "http": r["code"], "objects": 0,
              "error": (r["error"] or "")[:80]}
    tiles: list[dict] = []
    seen: set[str] = set()
    if r["code"] == 200:
        for path, label in TILE_RE.findall(r["text"]):
            label = html.unescape(label).strip()
            price = 0
            m = re.search(r"—\s*¥\s*([\d,]+)\s*$", label) or re.search(r"¥\s*([\d,]+)\s*$", label)
            if m:
                price = int(m.group(1).replace(",", ""))
            title = re.sub(r"\s*[-—]\s*¥[\d,]+\s*$", "", label).strip()
            key = path
            if key in seen:
                continue
            seen.add(key)
            tiles.append({
                "path": path,
                "title": title,
                "price_jpy": price,
                "used": "/used/" in path,
                "product_id": path.rstrip("/").split("/")[-1],
            })
            if len(tiles) >= limit:
                break
    status["objects"] = len(tiles)
    return {"tiles": tiles, "status": status}


def snkr_pick(query: str, must: list[str], *, allow_used: bool = False,
              want_code: str = "", max_price: int = 0, exclude: list[str] | None = None,
              pick: str = "min") -> dict:
    """검색 결과에서 must 토큰이 모두 들어간 타일 중 최저가.

    want_code(스타일코드)가 있으면 ① 상품 경로가 /products/{코드} 인 정식 상품 타일을
    먼저 쓰고, 없을 때만 제목에 코드가 들어간 매물을 쓴다. 중고(中古) 타일은 제외한다.
    """
    res = snkr_search(query)
    want = norm(want_code) if want_code else ""
    ex = [norm(x) for x in (exclude or []) if x]

    def ok(t: dict) -> bool:
        if t["used"] and not allow_used:
            return False
        if not allow_used and "中古" in t["title"]:
            return False
        if t["price_jpy"] <= 0:
            return False
        if max_price and t["price_jpy"] > max_price:
            return False
        n = norm(t["title"])
        if any(x in n for x in ex):
            return False
        return all(norm(m) in n for m in must)

    cands: list[dict] = []
    if want:
        exact = [t for t in res["tiles"]
                 if t["price_jpy"] > 0 and ok(t)
                 and (t["path"].rstrip("/").lower().endswith("/products/" + want_code.lower())
                      or norm(t["product_id"]) == want)]
        if exact:
            cands = exact
    if not cands:
        cands = [t for t in res["tiles"] if ok(t) and (not want or want in norm(t["title"]))]
    cands.sort(key=lambda t: t["price_jpy"])
    # 아패럴은 같은 모델도 색·시즌·상태가 섞여 한 건짜리 이상치가 자주 나온다.
    # pick="median" 이면 매칭된 타일 가격의 중앙값을 쓴다(3건 이상일 때만).
    if pick == "median" and len(cands) >= 3:
        prices = sorted(t["price_jpy"] for t in cands)
        med = prices[len(prices) // 2]
        cands.sort(key=lambda t: abs(t["price_jpy"] - med))
    out = {"found": bool(cands), "price_jpy": 0, "title": "", "url": "", "candidates": len(cands),
           "status": res["status"], "alt": [c["title"] for c in cands[:3]]}
    if cands:
        best = cands[0]
        out.update({"price_jpy": best["price_jpy"], "title": best["title"],
                    "url": "https://snkrdunk.com/" + best["path"],
                    "spread": [c["price_jpy"] for c in cands[:5]]})
    return out


# ---------------------------------------------------------------------------
# 価格.com
# ---------------------------------------------------------------------------
_KK_ITEM_SPLIT = re.compile(r'<div class="p-resultItem_in p-item">')


def kakaku_search(query: str, *, limit: int = 20) -> dict:
    """価格.com 상품 검색. 검색어는 Shift_JIS 로 퍼센트 인코딩(UTF-8 이면 404)."""
    enc = urllib.parse.quote((query or "").encode("cp932", errors="replace"))
    url = f"https://kakaku.com/search_results/?query={enc}&act=Input"
    r = fetch(url)
    status = {"source": "kakaku.com", "http": r["code"], "objects": 0,
              "error": (r["error"] or "")[:80]}
    items: list[dict] = []
    if r["code"] == 200:
        blocks = _KK_ITEM_SPLIT.split(r["text"])[1:]
        for b in blocks[:limit]:
            b = b[:9000]
            nm = re.search(r'class="s-targetLink"[^>]*>(.*?)</a>', b, re.S)
            href = re.search(r'href="(https://kakaku\.com/item/[^"]+)"', b)
            price = re.search(r'class="p-item_priceNum"[^>]*>(.*?)</em>', b, re.S)
            shops = re.search(r'p-item_shopCounts_num[^>]*>([\d,]+)</span>', b)
            maker = re.search(r'class="p-item_maker"[^>]*>(.*?)</p>', b, re.S)
            if not nm or not href:
                continue
            name = re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", "", nm.group(1)))).strip()
            items.append({
                "name": name,
                "maker": re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", "", maker.group(1)))).strip()
                         if maker else "",
                "url": href.group(1),
                "price_jpy": yen(price.group(1)) if price else 0,
                "shops": int(shops.group(1).replace(",", "")) if shops else 0,
                "market_id": "/item/S" in href.group(1),
            })
    status["objects"] = len(items)
    return {"items": items, "status": status}


def kakaku_pick(query: str, must: list[str], *, min_shops: int = 1,
                exclude: list[str] | None = None) -> dict:
    """검색 결과에서 must 토큰이 모두 들어간 新品 상품 중 최저가.

    점포 수가 표시되지 않는 マーケット(개인·중고) 상품은 비교 대상이 아니므로 뺀다.
    """
    res = kakaku_search(query)
    ex = [norm(x) for x in (exclude or []) if x]
    cands = []
    for it in res["items"]:
        if it["price_jpy"] <= 0:
            continue
        if it["market_id"] or (it["shops"] or 0) < min_shops:
            continue
        n = norm(it["name"])
        if any(x in n for x in ex):
            continue
        if any(norm(m) not in n for m in must):
            continue
        cands.append(it)
    cands.sort(key=lambda i: i["price_jpy"])
    out = {"found": bool(cands), "price_jpy": 0, "title": "", "url": "", "shops": 0,
           "candidates": len(cands), "status": res["status"]}
    if cands:
        best = cands[0]
        out.update({"price_jpy": best["price_jpy"], "title": best["name"],
                    "url": best["url"], "shops": best["shops"]})
    return out


# ---------------------------------------------------------------------------
# Yahoo!オークション (현재 경매가만 — 낙찰 이력 /closedsearch/ 는 robots Disallow)
# ---------------------------------------------------------------------------
def yahoo_search(query: str, *, pages: int = 1) -> dict:
    url = ("https://auctions.yahoo.co.jp/search/search?p=" + urllib.parse.quote(query)
           + "&ei=UTF-8&b=1")
    r = fetch(url)
    status = {"source": "auctions.yahoo.co.jp", "http": r["code"], "objects": 0,
              "error": (r["error"] or "")[:80]}
    rows: list[dict] = []
    if r["code"] == 200:
        m = re.search(r'<script id="__NEXT_DATA__" type="application/json">(.*?)</script>',
                      r["text"], re.S)
        if m:
            try:
                data = json.loads(m.group(1))
            except Exception:
                data = None
            if data is not None:
                for node in _walk_items(data):
                    rows.append(node)
    status["objects"] = len(rows)
    return {"items": rows, "status": status}


def _walk_items(node, depth: int = 0):
    if depth > 14:
        return
    if isinstance(node, dict):
        price = node.get("price")
        title = node.get("title")
        if isinstance(title, str) and isinstance(price, (int, float)) and price > 0:
            yield {"title": title, "price": int(price),
                   "end": node.get("endTime") or "",
                   "id": node.get("auctionId") or ""}
        for v in node.values():
            yield from _walk_items(v, depth + 1)
    elif isinstance(node, list):
        for v in node:
            yield from _walk_items(v, depth + 1)


def yahoo_median(query: str, must: list[str], *, drop_pct: float = 0.25) -> dict:
    """현재 경매가의 중앙값. 상·하위 drop_pct 만큼 잘라 이상치를 뺀다."""
    res = yahoo_search(query)
    prices = []
    for it in res["items"]:
        n = norm(it["title"])
        if any(norm(m) not in n for m in must):
            continue
        prices.append(it["price"])
    prices.sort()
    out = {"found": False, "median_jpy": 0, "median_trim_jpy": 0, "n": len(prices),
           "min": prices[0] if prices else 0, "max": prices[-1] if prices else 0,
           "status": res["status"]}
    if len(prices) >= 3:
        k = int(len(prices) * drop_pct)
        core = prices[k:len(prices) - k] or prices
        out.update({"found": True,
                    "median_jpy": prices[len(prices) // 2],
                    "median_trim_jpy": core[len(core) // 2]})
    return out
