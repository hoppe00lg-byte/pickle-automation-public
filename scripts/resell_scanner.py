#!/usr/bin/env python3
"""
resell_scanner.py — 해외직구 vs 국내 시세 순마진 스캐너
======================================================

매일 한 번 돌려서 '해외에서 사서 국내에 팔면 관부가세·수수료·배송비를 빼고도
얼마가 남는지'를 계산하고, 남는 순서로 리포트를 남긴다.

  python3 scripts/resell_scanner.py                 # 오늘 날짜로 스캔
  python3 scripts/resell_scanner.py --top 15        # 상위 15개까지
  python3 scripts/resell_scanner.py --no-musinsa    # 무신사 시세 확인 생략
  python3 scripts/resell_scanner.py --no-cards      # 기념카드(TCG) 스캔 생략
  python3 scripts/resell_scanner.py --no-global     # 해외직구 품목(전자기기·캠핑·생활·레고/피규어) 생략
  python3 scripts/resell_scanner.py --global-top 15 # 해외직구 콘솔 요약 개수
  python3 scripts/resell_scanner.py --dry-run       # 파일 쓰지 않고 콘솔만

출력
  reports/resell-margin/YYYY-MM-DD.md    사람용 리포트
  reports/resell-margin/YYYY-MM-DD.json  그날 전체 결과
  reports/resell-margin/latest.json      최신 결과(자동화·앱 연동용)
  reports/resell-margin/cards-*.md/json    기념카드(TCG: 포켓몬·원피스·유희왕) 국내외 시세·마진
  reports/resell-margin/global-*.md/json   해외직구 품목(전자기기·캠핑·생활용품·레고/피규어·명품·컨템포러리) 마진

가격·환율·수수료는 전부 실제 조회값이며, 조회에 실패한 소스는 리포트에 그대로 적는다.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
from datetime import datetime, timedelta, timezone

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

import resell_calc as calc          # noqa: E402
import resell_sources as src        # noqa: E402

REPO_ROOT = os.path.dirname(HERE)
OUT_DIR = os.path.join(REPO_ROOT, "reports", "resell-margin")
KST = timezone(timedelta(hours=9))

# 인기 모델 검색어 — 가격은 매번 실제 조회한다(목록은 '무엇을 볼지'만 정한다)
WATCH_TERMS = [
    "dunk low",
    "air force 1",
    "air max 90",
    "air max 95",
    "jordan 1 low",
    "jordan 4",
    "pegasus",
    "vomero",
    "blazer",
    "tech fleece",
    "windrunner",
    "metcon",
]

ITEM_TYPE_BY_NIKE = {
    "FOOTWEAR": "footwear",
    "APPAREL": "apparel",
    "EQUIPMENT": "equipment",
    "BAG": "bag",
}


def style_type(p: dict) -> str:
    return ITEM_TYPE_BY_NIKE.get(p.get("product_type", ""), "default")


def scan(terms: list[str], use_musinsa: bool, cfg: dict, verbose: bool = True,
         max_lookups: int = 24) -> dict:
    statuses: list[dict] = []
    us: dict[str, dict] = {}

    # 1) 미국 판매 후보 수집(검색어별)
    for term in terms:
        res = src.nike_search(term, market="US", count=30)
        st = res["status"]
        statuses.append({"source": f"nike_us:{term}", **st})
        for p in res["products"]:
            us.setdefault(p["styleColor"], p)
        if verbose:
            print(f"  · nike US '{term}': {len(res['products'])}종 (http={st['http']})", flush=True)
        time.sleep(1.0)

    # 2) 조회할 후보 선별 — 할인폭, 판매중, 가격대
    max_usd = float(cfg.get("candidate_max_usd", 260))
    cand = [p for p in us.values()
            if p["price"] > 0 and p["price"] <= max_usd and p.get("available", True)]
    cand.sort(key=lambda p: ((p["full_price"] - p["price"]) / p["full_price"] if p["full_price"] else 0),
              reverse=True)
    cand = cand[:max_lookups]
    if verbose:
        print(f"  · 미국 후보 {len(us)}종 중 {len(cand)}종 한국 가격 조회", flush=True)

    # 3) 상품코드로 한국 재고·가격 확인(코드 일치만 채택)
    pairs = []
    kr_seen = 0
    for p in cand:
        res = src.nike_search(p["styleColor"], market="KR", count=10)
        statuses.append({"source": "nike_kr:" + p["styleColor"], **res["status"]})
        kr_seen += len(res["products"])
        hit = next((k for k in res["products"] if k["styleColor"] == p["styleColor"]), None)
        match = "exact"
        if not hit:
            # 같은 모델(코드 앞자리 동일)·다른 색상이면 모델 기준 시세로 채택
            prefix = p["styleColor"].split("-")[0]
            same_model = [k for k in res["products"]
                          if k["price"] > 0 and k["styleColor"].split("-")[0] == prefix]
            if same_model:
                prices = sorted(k["price"] for k in same_model)
                med = prices[len(prices) // 2]
                hit = next(k for k in same_model if k["price"] == med)
                match = "model"
        if hit and hit["price"] > 0:
            pairs.append({"us": p, "kr": hit, "match": match})
        time.sleep(1.0)
    if verbose:
        print(f"  · 한국 응답 {kr_seen}건 · 상품코드 일치 {len(pairs)}쌍", flush=True)

    rows = []
    # 1차: 국내 공식가 기준으로 계산 → 마진 큰 순서
    for pr in pairs:
        u, k = pr["us"], pr["kr"]
        m = calc.compute(
            price_local=u["price"], currency="USD", origin="US",
            item_type=style_type(u), weight_kg=None,
            domestic_price_krw=k["price"], cfg=cfg,
        )
        rows.append({
            "sku": u["styleColor"],
            "match": pr["match"],
            "kr_sku": k["styleColor"],
            "name_us": u["name"], "name_kr": k["name"],
            "product_type": u["product_type"],
            "us_price_usd": u["price"], "us_full_price_usd": u["full_price"],
            "kr_price_krw": k["price"],
            "us_url": u["url"], "kr_url": k["url"],
            "domestic_basis": "Nike KR 공식가" if pr["match"] == "exact" else "Nike KR 동일모델(다른 색상)",
            "domestic_source": "api.nike.com(KR)",
            **m,
        })
    rows.sort(key=lambda r: r["net_margin_krw"], reverse=True)

    # 2차: 상위 후보만 무신사 실판매가로 재계산(더 낮으면 그 가격을 국내 시세로)
    musinsa_status = {"source": "www.musinsa.com", "checked": 0, "hit": 0, "http": 0, "error": ""}
    if use_musinsa and rows:
        for row in rows[: int(cfg.get("musinsa_check_n", 6))]:
            res = src.musinsa_price_for_code(row["sku"])
            musinsa_status["checked"] += 1
            if res:
                musinsa_status["http"] = res["status"]["http"]
                musinsa_status["hit"] += 1
                if res["price"] < row["domestic_price_krw"]:
                    m = calc.compute(
                        price_local=row["us_price_usd"], currency="USD", origin="US",
                        item_type=ITEM_TYPE_BY_NIKE.get(row["product_type"], "default"),
                        weight_kg=None, domestic_price_krw=res["price"], cfg=cfg,
                    )
                    row.update({**m, "domestic_basis": "무신사 실판매가",
                                "domestic_source": "www.musinsa.com",
                                "musinsa_url": res["url"], "musinsa_name": res["name"]})
                else:
                    row["musinsa_price_krw"] = res["price"]
            time.sleep(4.0)   # 무신사는 연속 요청에 민감 — 간격을 둔다
        rows.sort(key=lambda r: r["net_margin_krw"], reverse=True)

    return {"rows": rows, "statuses": statuses, "musinsa": musinsa_status,
            "counts": {"us": len(us), "kr": kr_seen, "pairs": len(pairs)}}


# ---------------------------------------------------------------------------
# 출력
# ---------------------------------------------------------------------------
def won(n: float | int) -> str:
    n = int(round(n))
    sign = "-" if n < 0 else ""
    return f"{sign}{abs(n):,}원"


def render_md(day: str, now: datetime, fx: dict, cfg: dict, result: dict,
              top_n: int) -> str:
    rows = result["rows"]
    counts = result["counts"]
    ms = result["musinsa"]
    highlight = [r for r in rows if r["net_margin_krw"] >= int(cfg["highlight_min_margin_krw"])]
    top = rows[:top_n]

    L: list[str] = []
    L.append(f"# 리셀 마진 스캔 · {day}")
    L.append("")
    where = "GitHub Actions" if os.environ.get("GITHUB_ACTIONS") == "true" else "로컬 실행"
    L.append(f"- 생성: {now.strftime('%Y-%m-%d %H:%M')} KST ({where})")
    L.append(f"- 환율: USD/KRW **{fx['usd_krw']:,.2f}** ({fx['source']}"
             + (f", {fx['date']}" if fx.get("date") else "") + ")")
    L.append(f"- 수집: Nike US {counts['us']}종 · Nike KR {counts['kr']}종 · "
             f"상품코드 일치 **{counts['pairs']}쌍**"
             + (f" · 무신사 시세 확인 {ms['hit']}/{ms['checked']}건" if ms["checked"] else ""))
    L.append(f"- 순마진 {won(cfg['highlight_min_margin_krw'])} 이상: **{len(highlight)}건**")
    L.append("")
    L.append("## 순마진 상위 " + str(min(top_n, len(top))) + "개")
    L.append("")
    if not top:
        L.append("_오늘은 조건을 만족하는 매칭 상품이 없습니다._")
    else:
        L.append("| # | 상품 | 해외가 | 관부가세 | 국내 시세 | 판매가(정산) | 순마진 | ROI | 일치 |")
        L.append("|---|---|---|---|---|---|---|---|---|")
        for i, r in enumerate(top, 1):
            mark = "🔴 " if r["highlight"] else ""
            name = r["name_kr"] or r["name_us"]
            basis = "무신사" if r["domestic_basis"].startswith("무신사") else "나이키KR"
            L.append(
                f"| {i} | {mark}[{name[:34]}]({r['kr_url']})<br>`{r['sku']}` | "
                f"${r['us_price_usd']:,.2f} | {won(r['customs_total_krw'])} | "
                f"{won(r['domestic_price_krw'])} ({basis}) | "
                f"{won(r['sell_price_krw'])} ({won(r['settlement_krw'])}) | "
                f"**{won(r['net_margin_krw'])}** | {r['roi_pct']:+.1f}% | "
                f"{'동일코드' if r['match'] == 'exact' else '동일모델' } |"
            )
    L.append("")
    L.append("## 계산 근거(상위 5개)")
    L.append("")
    for r in top[:5]:
        L.append(f"### {r['name_kr'] or r['name_us']} `{r['sku']}`")
        L.append(f"- 해외 구매가: ${r['us_price_usd']:,.2f} × {r['fx_rate']:,.2f}원 = "
                 f"{won(r['buy_krw'])} (+카드수수료 {won(r['card_fee_krw'])})")
        L.append(f"- 국제 배송: {r['weight_kg']}kg 기준 {won(r['intl_shipping_krw'])}")
        taxed = "과세" if r["customs_taxable"] else f"면세(물품가 {won(r['customs_limit_krw'])} 이하)"
        L.append(f"- 관부가세: {taxed} · 관세 {r['customs_duty_rate_pct']:.0f}% {won(r['customs_duty_krw'])} "
                 f"+ 부가세 {won(r['customs_vat_krw'])} + 통관수수료 {won(r['customs_fee_krw'])} "
                 f"= **{won(r['customs_total_krw'])}**")
        L.append(f"- 투입 원가: {won(r['invested_krw'])}")
        L.append(f"- 국내 시세: {won(r['domestic_price_krw'])} ({r['domestic_basis']}, {r['domestic_source']})")
        L.append(f"- 판매: {won(r['sell_price_krw'])} − 수수료 {won(r['sell_fee_krw'])} "
                 f"− 국내배송 {won(r['domestic_shipping_krw'])} = 정산 {won(r['settlement_krw'])}")
        L.append(f"- **순마진 {won(r['net_margin_krw'])} (ROI {r['roi_pct']:+.1f}%)**")
        L.append(f"- 링크: 해외 {r['us_url']} · 국내 {r['kr_url']}")
        L.append("")
    L.append("## 읽는 법·주의")
    L.append("")
    ch_key = cfg["sell"].get("channel", "resell")
    ch = cfg["sell"]["channels"].get(ch_key) or cfg["sell"]["channels"]["resell"]
    disc = float(cfg["sell"].get("resale_discount_pct", 0))
    disc_txt = (f"국내 시세에서 {disc:.0f}% 낮춘 값" if disc else "국내 시세 그대로")
    L.append(f"- 판매가는 {disc_txt}이고, {ch['label']} 수수료 {ch['fee_pct']:.1f}%·국내 택배 "
             f"{won(ch['shipping_krw'])}를 뺀 금액이 정산액입니다. "
             f"안전마진을 두려면 `scripts/resell_config.json`의 `resale_discount_pct`를 올리세요.")
    L.append("- 면세 한도는 **미국 $200(물품가격 기준)**. 넘으면 관세 13%(신발·의류) + 부가세 10% + 통관 수수료 4,000원이 붙습니다.")
    L.append("- 국제 배송비는 배대지 예시 요율(0.5kg 9,900원부터)입니다. 실제 계약 요율이 다르면 `scripts/resell_config.json`만 고치면 됩니다.")
    L.append("- 상품코드가 같거나(`동일코드`), 코드 앞자리가 같은 같은 모델(`동일모델`, 색상만 다름)일 때만 비교합니다. "
             "색상이 다르면 국내 시세는 그 모델 색상들의 중앙값입니다.")
    L.append("- 표시된 국내 시세는 '지금 팔면 받을 수 있는 값'이 아니라 '그 가격대에 팔린다'는 참고값입니다. 재고·할인은 수시로 바뀝니다.")
    L.append("")
    L.append("## 소스 상태")
    L.append("")
    L.append("| 소스 | 결과 |")
    L.append("|---|---|")
    L.append(f"| 환율 | {fx['source']} {'✅' if fx['live'] else '⚠️ 설정값'} |")
    agg: dict[str, dict] = {}
    for st in result["statuses"]:
        key = st["source"].split(":")[0]
        a = agg.setdefault(key, {"ok": 0, "miss": 0, "fail": 0, "err": ""})
        if st["http"] == 200 and st["objects"]:
            a["ok"] += 1
        elif st["http"] == 200:
            a["miss"] += 1          # 해당 상품이 그 시장에 없음(소스는 정상)
        else:
            a["fail"] += 1
            a["err"] = a["err"] or st.get("error", "") or f"http={st['http']}"
    for key, a in agg.items():
        total = a["ok"] + a["miss"] + a["fail"]
        mark = "✅" if not a["fail"] else ("⚠️" if a["ok"] or a["miss"] else "❌")
        note = f"{a['ok']}/{total} 가격 확보"
        if a["miss"]:
            note += f" · 미판매(응답 0건) {a['miss']}"
        if a["fail"]:
            note += f" · 실패 {a['fail']} ({a['err'][:40]})"
        L.append(f"| {key} | {mark} {note} |")
    if ms["checked"]:
        mark = "✅" if ms["hit"] else "⚠️"
        L.append(f"| musinsa | {mark} {ms['hit']}/{ms['checked']} 코드 일치 |")
    L.append("")
    L.append("> KREAM·네이버 쇼핑·다나와·11번가·G마켓·쿠팡·아마존·이베이·라쿠텐·유니클로는 "
             "GitHub Actions 서버(해외 IP)에서 차단(403/418/500/로봇 페이지)되어 이번 버전에서 제외했습니다. "
             "국내 시세는 나이키 공식가와 무신사 실판매가로 대체합니다.")
    L.append("")
    return "\n".join(L)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--top", type=int, default=10)
    ap.add_argument("--terms", default="", help="쉼표로 구분해 검색어를 직접 지정")
    ap.add_argument("--musinsa", action="store_true", help="무신사 시세 확인(연속 요청 시 차단됨)")
    ap.add_argument("--no-musinsa", action="store_true", help="(기본값) 무신사 확인 생략")
    ap.add_argument("--no-cards", "--no-pokemon", dest="no_cards", action="store_true",
                    help="기념카드(포켓몬·원피스·유희왕) 스캔 생략")
    ap.add_argument("--cards-only", "--pokemon-only", dest="cards_only", action="store_true",
                    help="기념카드만 스캔(신발·직구 생략)")
    ap.add_argument("--card-game", default="", help="카드 게임 지정(pokemon,onepiece,yugioh)")
    ap.add_argument("--no-global", action="store_true", help="해외직구 품목 스캔 생략")
    ap.add_argument("--global-top", type=int, default=15, help="해외직구 콘솔·리포트 상위 개수")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--date", default="", help="YYYY-MM-DD (기본: 오늘 KST)")
    args = ap.parse_args()

    now = datetime.now(KST)
    day = args.date or now.strftime("%Y-%m-%d")
    terms = [t.strip() for t in args.terms.split(",") if t.strip()] or WATCH_TERMS

    cfg = calc.load_config()
    cache = os.path.join(REPO_ROOT, ".cache", "fx.json")
    fx = calc.fetch_fx(cfg, cache)
    cfg["_usd_krw"] = fx["usd_krw"]
    cfg["_jpy_krw"] = fx["jpy_krw"]

    print(f"[resell] {day} · USD/KRW {fx['usd_krw']:,.2f} ({fx['source']})")
    use_musinsa = bool(args.musinsa) and not args.no_musinsa

    if args.cards_only:
        import cards_scanner
        games = [g for g in args.card_game.split(",") if g.strip()]
        cards_scanner.run(top_n=args.top, games=games or None, verbose=True)
        return 0

    result = scan(terms, use_musinsa=use_musinsa, cfg=cfg,
                  max_lookups=int(cfg.get("max_lookups", 24)))

    md = render_md(day, now, fx, cfg, result, args.top)
    payload = {
        "date": day,
        "generated_at": now.isoformat(),
        "fx": fx,
        "config": {
            "de_minimis_usd": cfg["duty"]["de_minimis_usd"],
            "duty_rate_pct": cfg["duty"]["duty_rate_pct"],
            "vat_pct": cfg["duty"]["vat_pct"],
            "resale_discount_pct": cfg["sell"]["resale_discount_pct"],
            "sell_fee_pct_naver": cfg["sell"]["channels"]["naver"]["fee_pct"],
            "highlight_min_margin_krw": cfg["highlight_min_margin_krw"],
        },
        "counts": result["counts"],
        "musinsa": result["musinsa"],
        "sources": result["statuses"],
        "items": result["rows"],
        "highlights": [r for r in result["rows"] if r["highlight"]][:30],
    }

    if args.dry_run:
        print(md)
        return 0

    os.makedirs(OUT_DIR, exist_ok=True)
    with open(os.path.join(OUT_DIR, f"{day}.md"), "w", encoding="utf-8") as f:
        f.write(md)
    with open(os.path.join(OUT_DIR, f"{day}.json"), "w", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False, indent=1)
    with open(os.path.join(OUT_DIR, "latest.json"), "w", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False, indent=1)

    top = result["rows"][:3]
    print(f"[resell] 매칭 {result['counts']['pairs']}쌍 · 상위:")
    for r in top:
        print(f"   - {r['name_kr'][:30]} {won(r['net_margin_krw'])} (ROI {r['roi_pct']:+.1f}%)")
    print(f"[resell] 리포트: reports/resell-margin/{day}.md")

    # 해외직구 품목(전자기기·캠핑·생활용품·레고/피규어·명품·컨템포러리) — 같은 리포트 폴더에 global-*.json
    if not args.no_global:
        try:
            import global_scanner
            global_scanner.run(top_n=args.global_top, cfg=cfg)
        except Exception as e:  # noqa: BLE001 - 직구 품목 실패가 기존 리포트를 망치지 않게
            print(f"[resell] 해외직구 품목 스캔 실패: {type(e).__name__}: {e}", flush=True)

    # 기념카드(TCG: 포켓몬·원피스·유희왕) — 같은 워크플로에서 이어서 스캔한다.
    if not args.no_cards:
        try:
            import cards_scanner
            cards_scanner.run(top_n=max(10, args.top), verbose=True)
        except Exception as e:  # noqa: BLE001 - 카드 스캔 실패가 신발 리포트를 망치지 않게
            print(f"[resell] 기념카드 스캔 실패: {type(e).__name__}: {e}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
