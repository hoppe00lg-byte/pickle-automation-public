#!/usr/bin/env python3
"""
probe_lux_sources.py — 해외 명품·컨템포러리 소스 생존 점검
============================================================

명품·컨템포러리 품목을 스캐너에 넣기 전에, 현재 실행 환경(GitHub Actions 와 같은
해외 데이터센터 IP)에서 실제로 상품명·품번(SKU)·가격·URL 이 조회되는 소스를 찾는 점검 스크립트.

  python3 scripts/probe_lux_sources.py              # 전체
  python3 scripts/probe_lux_sources.py --group shopify
  python3 scripts/probe_lux_sources.py --only amiparis.com,www.endclothing.com
  python3 scripts/probe_lux_sources.py --kr         # 국내(에누리) 품번 매칭만

점검 내용
  1) SHOPIFY  — /products.json?limit=250 이 200 으로 응답하고 상품명·SKU·가격이 들어오는가
  2) NOAPI    — 브랜드 공식몰이 Shopify 가 아닌 경우(코치·토리버치·랄프로렌·SSENSE·Cettire 등)
  3) KR       — 에누리에 스타일 코드가 상품명에 있는 매물이 있는가('브랜드 + 품번' 검색)

결과는 표준출력으로만 남긴다(파일 생성 없음). 2026-11-27 실측 결과는 global_sources.py
상단 설명에 정리해 두었다.
"""
from __future__ import annotations

import argparse
import json
import sys
import time

import global_sources as g
from resell_sources import fetch

# Shopify 상품 JSON 이 열려 있는(=자동 수집 가능한) 후보
SHOPIFY = [
    ("amiparis.com", "Ami Paris", "EUR"),
    ("www.stussy.com", "Stüssy", "USD"),
    ("www.isabelmarant.com", "Isabel Marant", "EUR"),
    ("www.thombrowne.com", "Thom Browne", "USD"),
    ("www.endclothing.com", "END. (편집샵)", "GBP"),
    ("www.brownsfashion.com", "Browns (편집샵)", "USD"),
    ("www.italist.com", "Italist (편집샵)", "USD"),
    ("www.slamjam.com", "Slam Jam (편집샵)", "EUR"),
    ("www.apc.fr", "A.P.C.", "EUR"),
    ("www.polene-paris.com", "Polène", "EUR"),
    ("www.byfar.com", "BY FAR", "USD"),
    ("www.cultgaia.com", "Cult Gaia", "USD"),
    ("www.mansurgavriel.com", "Mansur Gavriel", "USD"),
    ("www.wandler.com", "Wandler", "EUR"),
    ("www.pinko.com", "Pinko", "EUR"),
    ("www.rickowens.eu", "Rick Owens", "EUR"),
    ("www.bode.com", "Bode", "USD"),
    ("www.toteme-studio.com", "Totème", "SEK"),
    ("www.canadagoose.com", "Canada Goose", "CAD"),
    ("kith.com", "Kith (편집샵)", "USD"),
    ("www.notre-shop.com", "Notre (편집샵)", "USD"),
    ("www.a-cold-wall.com", "A-COLD-WALL*", "USD"),
]

# Shopify 가 아니라 상품 API 가 없거나 봇 차단으로 확인된 곳(참고용 기록)
NOAPI = [
    "www.coach.com", "www.toryburch.com", "www.ralphlauren.com", "www.michaelkors.com",
    "www.acnestudios.com", "www.ssense.com", "www.cettire.com", "www.farfetch.com",
    "www.mytheresa.com", "www.mrporter.com", "www.flannels.com", "hbx.com",
    "www.24s.com", "www.luisaviaroma.com", "www.moncler.com", "www.stoneisland.com",
    "www.jilsander.com", "www.goldengoose.com", "www.marcjacobs.com",
]

# 국내(에누리) 품번 매칭 확인용 표본 — (브랜드 한글 + 품번, 기대 품번)
KR_SAMPLES = [
    ("아미 UKC368", "UKC368"),
    ("아미 HKC361", "HKC361"),
    ("이자벨마랑 PM0002FA", "PM0002FA"),
    ("톰브라운 MKC661A", "MKC661A"),
    ("스톤아일랜드 L2S156100060", "L2S156100060"),
    ("몽클레르 1A536", "1A536"),
    ("골든구스 GWF00117", "GWF00117"),
    ("발렌시아가 트리플", "트리플"),
    ("바이파 앰버", "앰버"),
    ("질샌더 칸테", "칸테"),
]


def probe_shopify(host: str) -> tuple[bool, str]:
    r = fetch(f"https://{host}/products.json?limit=250", want_json=True, timeout=25, retries=0)
    if r["code"] != 200:
        return False, f"http={r['code']} bytes={r['bytes']}"
    try:
        prods = json.loads(r["text"]).get("products") or []
    except Exception:
        return False, f"http=200 json_parse_fail bytes={r['bytes']}"
    if not prods:
        return False, "http=200 products=0"
    v = (prods[0].get("variants") or [{}])[0]
    cur = g.shopify_currency(host)
    return True, (f"products={len(prods)} cur={cur or '?'} "
                  f"sku={v.get('sku')} price={v.get('price')} | {str(prods[0].get('title'))[:34]}")


def probe_noapi(host: str) -> tuple[bool, str]:
    r = fetch(f"https://{host}/products.json?limit=5", want_json=True, timeout=20, retries=0)
    what = {403: "봇 차단", 404: "Shopify 아님", 410: "페이지 폐쇄", 500: "서버 오류",
            401: "접근 거부", 200: "상품 JSON 아님"}.get(
        r["code"], "응답 없음" if r["code"] == 0 else f"http={r['code']}")
    return False, f"http={r['code']} ({what})"


def probe_kr(query: str, code: str) -> tuple[bool, str]:
    res = g.enuri_best(query, [code])
    if not res["found"]:
        return False, "매물 없음"
    return True, f"{res['price']:,}원 n={res['n']} | {res['name'][:44]}"


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--group", default="", help="shopify / noapi / kr")
    ap.add_argument("--only", default="", help="호스트·검색어 일부만(쉼표)")
    ap.add_argument("--kr", action="store_true", help="국내 품번 매칭만 점검")
    ap.add_argument("--sleep", type=float, default=0.8)
    args = ap.parse_args()
    only = {s.strip() for s in args.only.split(",") if s.strip()}

    print(f"# 명품·컨템포러리 소스 점검 · {time.strftime('%Y-%m-%d %H:%M:%S UTC', time.gmtime())}")
    ok = tot = 0

    if not args.kr and args.group in ("", "shopify"):
        print("\n## Shopify 상품 JSON")
        for host, label, cur in SHOPIFY:
            if only and host not in only:
                continue
            good, detail = probe_shopify(host)
            tot += 1
            ok += good
            print(f"[{'OK ' if good else 'FAIL'}] {host:<26} {label:<16} ({cur}) {detail}", flush=True)
            time.sleep(args.sleep)

    if not args.kr and args.group in ("", "noapi"):
        print("\n## Shopify 아님 / 차단")
        for host in NOAPI:
            if only and host not in only:
                continue
            good, detail = probe_noapi(host)
            tot += 1
            print(f"[{'OK ' if good else 'FAIL'}] {host:<26} {detail}", flush=True)
            time.sleep(args.sleep)

    if args.group in ("", "kr") or args.kr:
        print("\n## 국내(에누리) 품번 매칭")
        for q, code in KR_SAMPLES:
            if only and not any(o in q for o in only):
                continue
            good, detail = probe_kr(q, code)
            tot += 1
            ok += good
            print(f"[{'OK ' if good else 'FAIL'}] {q:<24} code={code:<14} {detail}", flush=True)
            time.sleep(1.2)

    print(f"\n# {ok}/{tot} 성공")
    return 0


if __name__ == "__main__":
    sys.exit(main())
