#!/usr/bin/env python3
"""
global_scanner.py — 해외직구(미국·일본) 품목 실측 마진 스캐너
==============================================================

나이키 스니커즈·포켓몬 카드에 이어, 일본·미국·유럽에서 사 와 국내에 팔면 얼마가 남는지
전자기기·캠핑·생활용품·레고/피규어·명품·컨템포러리 99개 품목을 모델 코드(품번)로 매칭해 계산한다.

  python3 scripts/global_scanner.py                 # 오늘 날짜, 설정된 전체 품목
  python3 scripts/global_scanner.py --top 15        # 콘솔에 상위 15개
  python3 scripts/global_scanner.py --only camping  # 카테고리만
  python3 scripts/global_scanner.py --only lux      # 명품·컨템포러리만(같은 날 이전 결과와 합쳐짐)
  python3 scripts/global_scanner.py --limit 5 --dry-run

출력
  reports/resell-margin/global-YYYY-MM-DD.md      사람용 리포트
  reports/resell-margin/global-YYYY-MM-DD.json    그날 전체 결과(미매칭 포함)
  reports/resell-margin/global-latest.json        최신 결과(웹진 동기화용)

원칙
  · 가격은 전부 실제 조회값이다. 해외는 브랜드 공식 스토어의 공개 상품 JSON(또는 레고는
    Brickset 의 공식 RRP), 국내는 중고나라(web.joongna.com) 매물의 하위 25%(보수적) 시세를 쓴다.
  · 2026-12-24: 에누리(403 차단) → 중고나라(web.joongna.com)로 국내 시세 소스 교체
  · 상품명(모델 코드)이 일치하지 않으면 그 품목은 '미매칭'으로 남기고 계산하지 않는다.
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

import global_sources as gsrc     # noqa: E402
import resell_calc as calc        # noqa: E402

REPO_ROOT = os.path.dirname(HERE)
OUT_DIR = os.path.join(REPO_ROOT, "reports", "resell-margin")
CONFIG_PATH = os.path.join(HERE, "global_config.json")
KST = timezone(timedelta(hours=9))

CAT_LABEL = {
    "electronics": ("전자기기·음향·게임기", "Electronics"),
    "camping": ("캠핑·아웃도어", "Camping gear"),
    "camera": ("카메라·렌즈", "Cameras & lenses"),
    "golf": ("골프", "Golf"),
    "household": ("생활용품", "Home goods"),
    "lego": ("레고", "LEGO"),
    "figure": ("피규어·프라모델", "Figures & model kits"),
    "lux": ("명품·컨템", "Luxury & contemporary"),
}

UNIT_SYM = {"USD": "$", "JPY": "¥", "EUR": "€", "GBP": "£", "CAD": "C$", "SEK": "kr"}


# ---------------------------------------------------------------------------
# 수집
# ---------------------------------------------------------------------------
def fetch_overseas(item: dict) -> dict:
    shop = item["shop"]
    if shop["type"] == "shopify":
        return gsrc.shopify_lookup(shop["host"], shop.get("q") or item["name_en"],
                                   shop.get("must"), shop.get("exclude"))
    if shop["type"] == "shopify_style":
        return gsrc.shopify_style_lookup(shop["host"], shop.get("q") or item["name_en"],
                                         shop.get("must"), shop.get("exclude"), shop.get("code") or "")
    if shop["type"] == "brickset":
        return gsrc.brickset_rrp(shop["set"])
    return {"found": False, "status": {"source": shop.get("host", "?"), "http": 0,
                                       "objects": 0, "error": "unknown_shop_type"}}


def fetch_kr(item: dict, enuri_fallback: bool = False, joongna_pages: int = 1,
             joongna_delay: float | None = None) -> dict:
    """국내 시세 — 1순위 중고나라, enuri_fallback=true 면 마지막에 에누리(현재 403)."""
    kr = item.get("kr") or {}
    if not kr.get("q"):
        return {"found": False, "status": {"source": "web.joongna.com", "http": 0,
                                           "objects": 0, "error": "no_query"}}
    res = gsrc.joongna_best(kr["q"], kr.get("must") or [], kr.get("exclude"),
                            pages=max(1, int(joongna_pages or 1)), min_interval=joongna_delay)
    res["source"] = "joongna"
    if not res["found"] and enuri_fallback:
        e = gsrc.enuri_best(kr["q"], kr.get("must") or [], kr.get("exclude"))
        if e["found"]:
            e["median"] = e["p25"] = e["price"]
            e["source"] = "enuri"
            return e
    return res


def scan(items: list[dict], cfg: dict, verbose: bool = True) -> dict:
    gcfg = cfg.get("scan") or {}
    min_ratio = float(gcfg.get("kr_min_ratio", 0.35))
    min_ratio_jn = float(gcfg.get("kr_min_ratio_joongna", 0.1))
    max_rrp_ratio = float(gcfg.get("rrp_max_ratio", 1.6))
    lux_max_ratio = float(gcfg.get("lux_max_ratio", 2.5))
    ov_delay = float(gcfg.get("overseas_delay_sec", 0.5))
    kr_delay = float(gcfg.get("kr_delay_sec", 1.0))
    enuri_fallback = bool(gcfg.get("enuri_fallback", False))
    joongna_pages = int(gcfg.get("joongna_pages", 1) or 1)
    joongna_delay = float(gcfg.get("joongna_delay_sec", 3.0) or 0)

    statuses: list[dict] = []
    rows: list[dict] = []
    unmatched: list[dict] = []

    for i, item in enumerate(items, 1):
        ov = fetch_overseas(item)
        statuses.append({"key": item["key"], "scope": "overseas", **ov["status"]})
        time.sleep(ov_delay)
        kr = fetch_kr(item, enuri_fallback, joongna_pages, joongna_delay)
        statuses.append({"key": item["key"], "scope": "kr", **kr["status"]})
        time.sleep(kr_delay)

        label = CAT_LABEL.get(item["cat"], (item["cat"], item["cat"]))[0]
        if verbose:
            head = f"[{i:>2}/{len(items)}] {item['name_ko'][:26]:<28}"
        if not ov["found"]:
            unmatched.append({"key": item["key"], "name_ko": item["name_ko"], "cat": item["cat"],
                              "reason": "해외 가격 미확인", "detail": ov["status"].get("error", "")})
            if verbose:
                print(f"{head} 해외 미확인 ({ov['status']['source']} http={ov['status']['http']})", flush=True)
            continue
        if not kr["found"]:
            unmatched.append({"key": item["key"], "name_ko": item["name_ko"], "cat": item["cat"],
                              "reason": "국내 시세 미확인", "detail": f"검색어 {item['kr']['q']}"})
            if verbose:
                print(f"{head} ${ov['price']:,.2f} → 국내 미확인", flush=True)
            continue

        # 현지 부가세를 포함해 표시하는 매장(EU·UK)은 수출 구매 기준으로 부가세를 뺀 금액을 쓴다.
        vat_pct = float(item["shop"].get("vat_pct") or 0)
        price_local = ov["price"] / (1 + vat_pct / 100) if vat_pct else ov["price"]
        m = calc.compute(
            price_local=round(price_local, 2),
            currency=ov["currency"] or "USD", origin=item["origin"],
            item_type=item.get("item_type", "default"), weight_kg=item.get("weight_kg"),
            domestic_price_krw=kr["price"], cfg=cfg,
        )
        # 같은 모델이 아니라고 봐야 하는 경우(부품·사은품·깨진 매물)
        ratio = kr["price"] / m["buy_krw"] if m["buy_krw"] else 0
        price_kind = "rrp" if item["shop"]["type"] == "brickset" else "live"
        if price_kind == "rrp" and ratio > max_rrp_ratio:
            # 레고는 정가(RRP)만 조회되므로, 국내 등록가가 정가 환산액의 1.6배를 넘으면 단종·희소
            # 프리미엄이 섞인 것으로 보고 순위에서 뺀다(정가 대 정가 비교가 성립하지 않는다).
            # 국내에서 정상 유통되는 세트는 대개 정가 환산액의 1.1~1.4배 수준이다.
            unmatched.append({"key": item["key"], "name_ko": item["name_ko"], "cat": item["cat"],
                              "reason": "단종·희소 프리미엄(정가 대비 1.6배 초과)",
                              "detail": f"국내 {kr['price']:,}원 / 정가 환산 {m['buy_krw']:,}원"})
            if verbose:
                print(f"{head} 국내가 {kr['price']:,}원 — 단종 프리미엄으로 제외", flush=True)
            continue
        # 중고나라(중고 시세)는 신품 해외가보다 낮게 나오는 게 정상이라 하한을 따로 쓴다.
        min_ratio_use = min_ratio_jn if kr.get("source") == "joongna" else min_ratio
        if ratio < min_ratio_use:
            unmatched.append({"key": item["key"], "name_ko": item["name_ko"], "cat": item["cat"],
                              "reason": "국내가 비정상(모델 불일치 의심)",
                              "detail": f"{kr['price']:,}원 / 해외가 환산 {m['buy_krw']:,}원 (기준 {min_ratio_use:.2f})"})
            if verbose:
                print(f"{head} 국내가 {kr['price']:,}원 — 모델 불일치 의심으로 제외", flush=True)
            continue
        if item.get("cat") == "lux" and ratio > lux_max_ratio:
            unmatched.append({"key": item["key"], "name_ko": item["name_ko"], "cat": item["cat"],
                              "reason": f"국내가 해외가의 {lux_max_ratio:.1f}배 초과(모델 불일치 의심)",
                              "detail": f"{kr['price']:,}원 / 해외가 환산 {m['buy_krw']:,}원"})
            if verbose:
                print(f"{head} 국내가 {kr['price']:,}원 — 다른 모델로 보고 제외", flush=True)
            continue

        rows.append({
            "key": item["key"],
            "cat": item["cat"],
            "catKo": label,
            "catEn": CAT_LABEL.get(item["cat"], ("", item["cat"]))[1],
            "name_ko": item["name_ko"],
            "name_en": item["name_en"],
            "model": item["model"],
            "origin": item["origin"],
            "currency": m["currency"],
            "price_local": m["price_local"],
            "fx_rate": m["fx_rate"],
            "weight_kg": m["weight_kg"],
            "buy_krw": m["buy_krw"],
            "card_fee_krw": m["card_fee_krw"],
            "intl_shipping_krw": m["intl_shipping_krw"],
            "customs_limit_usd": m["customs_limit_usd"],
            "customs_limit_krw": m["customs_limit_krw"],
            "customs_taxable": m["customs_taxable"],
            "customs_duty_rate_pct": m["customs_duty_rate_pct"],
            "customs_duty_krw": m["customs_duty_krw"],
            "customs_individual_tax_krw": m["customs_individual_tax_krw"],
            "customs_education_tax_krw": m["customs_education_tax_krw"],
            "customs_individual_tax_threshold_krw": m["customs_individual_tax_threshold_krw"],
            "customs_vat_krw": m["customs_vat_krw"],
            "customs_fee_krw": m["customs_fee_krw"],
            "customs_total_krw": m["customs_total_krw"],
            "invested_krw": m["invested_krw"],
            "domestic_price_krw": m["domestic_price_krw"],
            "domestic_low_krw": kr["min"],
            "domestic_high_krw": kr["max"],
            "domestic_n": kr["n"],
            "domestic_median_krw": kr.get("median", kr["price"]),
            "domestic_p25_krw": kr.get("p25", kr["price"]),
            "domestic_total": kr.get("total"),
            "sell_price_krw": m["sell_price_krw"],
            "sell_fee_krw": m["sell_fee_krw"],
            "domestic_shipping_krw": m["domestic_shipping_krw"],
            "settlement_krw": m["settlement_krw"],
            "net_margin_krw": m["net_margin_krw"],
            "roi_pct": m["roi_pct"],
            "highlight": m["highlight"],
            "overseas_title": ov["title"],
            "overseas_url": ov["url"],
            "overseas_sku": ov.get("sku", ""),
            "list_price_local": round(ov["price"], 2),
            "vat_excluded_pct": vat_pct,
            "overseas_source": ov["status"]["source"] if isinstance(ov["status"], dict) else "",
            "kr_name": kr["name"],
            "kr_url": kr["url"],
            "price_kind": price_kind,
            "domestic_basis": ("중고나라 매물 하위 25%(보수적)" if kr.get("source") == "joongna"
                               else "에누리 최저가(모델 일치 매물 중앙값)"),
            "domestic_source": ("web.joongna.com" if kr.get("source") == "joongna" else "www.enuri.com"),
        })
        if verbose:
            print(f"{head} {m['currency']} {ov['price']:>9,.2f} → 국내 {kr['price']:>9,}원"
                  f" · 순마진 {m['net_margin_krw']:+,}원 ({m['roi_pct']:+.1f}%)", flush=True)

    rows.sort(key=lambda r: r["net_margin_krw"], reverse=True)
    for i, r in enumerate(rows, 1):
        r["rank"] = i

    by_cat: dict[str, dict] = {}
    for r in rows:
        c = by_cat.setdefault(r["cat"], {"items": 0, "positive": 0, "best": -10 ** 12})
        c["items"] += 1
        if r["net_margin_krw"] > 0:
            c["positive"] += 1
        c["best"] = max(c["best"], r["net_margin_krw"])
    for c in by_cat.values():
        if c["best"] == -10 ** 12:
            c["best"] = 0

    return {"rows": rows, "unmatched": unmatched, "statuses": statuses, "by_cat": by_cat,
            "counts": {"items": len(items), "matched": len(rows), "unmatched": len(unmatched),
                       "positive": sum(1 for r in rows if r["net_margin_krw"] > 0)}}


# ---------------------------------------------------------------------------
# 출력
# ---------------------------------------------------------------------------
def won(n: float | int) -> str:
    n = int(round(n))
    return f"{'-' if n < 0 else ''}{abs(n):,}원"


def render_md(day: str, now: datetime, fx: dict, cfg: dict, res: dict, top_n: int) -> str:
    rows = res["rows"]
    counts = res["counts"]
    L: list[str] = []
    L.append(f"# 해외직구 품목 마진 스캔 · {day}")
    L.append("")
    where = "GitHub Actions" if os.environ.get("GITHUB_ACTIONS") == "true" else "로컬 실행"
    L.append(f"- 생성: {now.strftime('%Y-%m-%d %H:%M')} KST ({where})")
    L.append(f"- 환율: USD/KRW **{fx['usd_krw']:,.2f}** · JPY/KRW **{fx['jpy_krw']:,.2f}** ({fx['source']})")
    L.append(f"- 품목 **{counts['items']}개** 감시 → 해외·국내 매칭 **{counts['matched']}개**"
             f" · 미매칭 {counts['unmatched']}개 · 순마진 플러스 **{counts['positive']}개**")
    cats = ", ".join(f"{CAT_LABEL.get(k, (k, k))[0]} {v['items']}" for k, v in sorted(res["by_cat"].items()))
    L.append(f"- 카테고리: {cats}")
    L.append("")

    L.append(f"## 순마진 상위 {min(top_n, len(rows))}개")
    L.append("")
    if not rows:
        L.append("_오늘은 매칭된 품목이 없습니다._")
    else:
        L.append("| # | 품목 | 카테고리 | 해외가 | 총원가 | 국내 시세 | 순마진 | ROI |")
        L.append("|---|---|---|---|---|---|---|---|")
        for r in rows[:top_n]:
            mark = "🔴 " if r["highlight"] else ""
            unit = UNIT_SYM.get(r["currency"], r["currency"] + " ")
            L.append(
                f"| {r['rank']} | {mark}[{r['name_ko'][:26]}]({r['overseas_url']})<br>`{r['model']}` | "
                f"{r['catKo']} | {unit}{r['price_local']:,.2f}{' (정가)' if r.get('price_kind') == 'rrp' else ''} | {won(r['invested_krw'])} | "
                f"{won(r['domestic_price_krw'])} | **{won(r['net_margin_krw'])}** | {r['roi_pct']:+.1f}% |")
    L.append("")

    L.append("## 카테고리별")
    L.append("")
    L.append("| 카테고리 | 매칭 | 플러스 | 최고 순마진 |")
    L.append("|---|---|---|---|")
    for cat, v in sorted(res["by_cat"].items(), key=lambda kv: kv[1]["best"], reverse=True):
        L.append(f"| {CAT_LABEL.get(cat, (cat, cat))[0]} | {v['items']} | {v['positive']} | {won(v['best'])} |")
    L.append("")

    L.append("## 계산 근거(상위 5개)")
    L.append("")
    for r in rows[:5]:
        unit = UNIT_SYM.get(r["currency"], r["currency"] + " ")
        L.append(f"### {r['name_ko']} `{r['model']}` ({r['origin']})")
        L.append(f"- 해외 구매가: {unit}{r['price_local']:,.2f} × {r['fx_rate']:,.2f}원 = {won(r['buy_krw'])}"
                 f" (+카드수수료 {won(r['card_fee_krw'])}) — {r['overseas_title'][:60]}"
                 + (f" · 표시가 {unit}{r['list_price_local']:,.2f}에서 현지 부가세 "
                    f"{r['vat_excluded_pct']:.0f}% 제외" if r.get("vat_excluded_pct") else ""))
        L.append(f"- 국제 배송: {r['weight_kg']}kg 기준 {won(r['intl_shipping_krw'])}")
        taxed = "과세" if r["customs_taxable"] else f"면세(물품가 {won(r['customs_limit_krw'])} 이하)"
        L.append(f"- 관부가세: {taxed} · 관세 {r['customs_duty_rate_pct']:.0f}% {won(r['customs_duty_krw'])}"
                 f" + 부가세 {won(r['customs_vat_krw'])} + 통관수수료 {won(r['customs_fee_krw'])}"
                 + (f" + 개별소비세 {won(r['customs_individual_tax_krw'])}"
                    f" + 교육세 {won(r['customs_education_tax_krw'])}"
                    f" (기준가 {won(r['customs_individual_tax_threshold_krw'])} 초과분)"
                    if r.get("customs_individual_tax_krw") else "")
                 + f" = **{won(r['customs_total_krw'])}**")
        L.append(f"- 투입 원가: {won(r['invested_krw'])}")
        L.append(f"- 국내 시세: {won(r['domestic_price_krw'])} "
                 f"(중고나라 매물 {r['domestic_n']}건 하위 25% · 중위 {r.get('domestic_median_krw', r['domestic_price_krw']):,}원, "
                 f"{r['domestic_low_krw']:,}~{r['domestic_high_krw']:,}원)"
                 f" — {r['kr_name'][:50]}")
        L.append(f"- 판매: {won(r['sell_price_krw'])} − 수수료 {won(r['sell_fee_krw'])}"
                 f" − 국내배송 {won(r['domestic_shipping_krw'])} = 정산 {won(r['settlement_krw'])}")
        L.append(f"- **순마진 {won(r['net_margin_krw'])} (ROI {r['roi_pct']:+.1f}%)**")
        L.append(f"- 링크: 해외 {r['overseas_url']} · 국내 {r['kr_url']}")
        L.append("")

    if res["unmatched"]:
        L.append("## 이번에 매칭되지 않은 품목")
        L.append("")
        L.append("| 품목 | 이유 | 상세 |")
        L.append("|---|---|---|")
        for u in res["unmatched"]:
            L.append(f"| {u['name_ko']} | {u['reason']} | {str(u['detail'])[:60]} |")
        L.append("")

    L.append("## 읽는 법·주의")
    L.append("")
    L.append("- 해외가는 미국·일본 브랜드 공식 스토어가 공개한 상품 JSON의 실제 판매가입니다. "
             "레고는 LEGO 공식 소비자가(RRP, 미국 기준)를 Brickset에서 읽으므로 표에 (정가)로 표시했습니다. "
             "국내 등록가가 정가의 1.6배를 넘는 세트(단종·희소 프리미엄)는 순위에서 뺍니다.")
    L.append("- 국내 시세는 중고나라(web.joongna.com) 검색 결과에서 **모델명이 맞는 매물만** 골라, "
             "삽니다·구합니다·예약중·부속품·케이스·가품·레플리카 문구와 중위값의 1/5~3배 밖 이상치를 뺀 뒤 "
             "**하위 25%(보수적)** 를 쓴 값입니다(매물 3건 이하면 중위값). 중고나라 등록가는 호가라 "
             "실제 체결가는 더 낮을 수 있습니다. 에누리는 403 차단으로 기본 경로에서 뺐습니다.")
    L.append("- 면세 한도는 미국 $200 · 일본·유럽·영국 $150(물품가격 기준)입니다. 넘으면 관세 8~13%(품목별)와 "
             "부가세 10%, 통관수수료 4,000원이 붙습니다. 가방·시계는 과세가격이 200만 원을 넘는 초과분에 "
             "개별소비세 20%와 그 30%의 교육세가 더 붙습니다(개별소비세법).")
    L.append("- 명품·컨템 매장이 유럽·영국이면 표시가에 현지 부가세(20%)가 포함되어 있습니다. "
             "수출 구매(비EU 배송) 기준으로 부가세를 뺐 금액으로 계산했고, 계산 근거에 표시가와 함께 적었습니다.")
    L.append("- 명품·컨템은 브랜드 공식몰·편집샵 상품 페이지의 실판매가와 중고나라 매물을 **스타일 코드(품번)**로 "
             "맞췄습니다. 코드를 쓰기 어려운 모델은 국내 상품명으로 맞췄고, 해외가의 "
             f"{(cfg.get('scan') or {}).get('lux_max_ratio', 2.5)}배를 넘거나 35%에 못 미치는 국내가는 "
             "다른 모델로 보고 뺐습니다.")
    L.append("- 국제 배송비는 배대지 예시 요율(무게 구간)입니다. 실제 계약 요율이 다르면 "
             "`scripts/resell_config.json`만 고치면 됩니다.")
    L.append("- 표의 국내 시세는 '지금 이 가격에 팔린다'는 체결가가 아니라 판매 등록가 기준입니다.")
    L.append("")

    L.append("## 소스 상태")
    L.append("")
    L.append("| 소스 | 결과 |")
    L.append("|---|---|")
    agg: dict[str, dict] = {}
    for st in res["statuses"]:
        key = st["source"]
        a = agg.setdefault(key, {"ok": 0, "miss": 0, "fail": 0, "err": ""})
        if st["http"] == 200 and st.get("objects"):
            a["ok"] += 1
        elif st["http"] == 200:
            a["miss"] += 1
        else:
            a["fail"] += 1
            a["err"] = a["err"] or st.get("error") or f"http={st['http']}"
    for key, a in sorted(agg.items(), key=lambda kv: -(kv[1]["ok"])):
        total = a["ok"] + a["miss"] + a["fail"]
        mark = "✅" if not a["fail"] else ("⚠️" if a["ok"] or a["miss"] else "❌")
        note = f"{a['ok']}/{total} 응답"
        if a["miss"]:
            note += f" · 결과 0건 {a['miss']}"
        if a["fail"]:
            note += f" · 실패 {a['fail']} ({a['err'][:36]})"
        L.append(f"| {key} | {mark} {note} |")
    L.append("")
    L.append("> 다나와·네이버 쇼핑·쿠팡·11번가·G마켓·KREAM·아마존·라쿠텐은 GitHub Actions(해외 IP)에서 "
             "차단(403/418/500/520/로봇 페이지)되어 쓰지 않습니다. 국내 시세는 중고나라 한 곳으로 통일했습니다 "
             "(에누리 403 · 다나와 403 · 번개장터 검색 API CloudFront 403). "
             "코치·토리버치·랄프로렌·마이클코어스·아크네·SSENSE·Cettire·Farfetch·Mytheresa·Mr Porter는 "
             "상품 API 가 달혀 있거나 봇 차단(403·404·410)이라 넣지 못했습니다.")
    L.append("")
    return "\n".join(L)


def build_payload(day: str, now: datetime, fx: dict, cfg: dict, res: dict) -> dict:
    return {
        "kind": "global",
        "date": day,
        "generated_at": now.isoformat(),
        "fx": fx,
        "config": {
            "de_minimis_usd": cfg["duty"]["de_minimis_usd"],
            "individual_tax": cfg["duty"].get("individual_tax"),
            "resale_discount_pct": cfg["sell"]["resale_discount_pct"],
            "highlight_min_margin_krw": cfg["highlight_min_margin_krw"],
        },
        "counts": res["counts"],
        "categories": res["by_cat"],
        "items": res["rows"],
        "unmatched": res["unmatched"],
        "sources": res["statuses"],
    }


def _merge_partial(prev: dict, res: dict, all_items: int) -> dict:
    """카테고리 일부만 다시 돌렸을 때 같은 날짜의 이전 결과와 합친다.

    `--only camping,lux` 처럼 나눠 돌리면 나머지 카테고리 결과를 잃지 않게 하려는 것.
    """
    cats = {r["cat"] for r in res["rows"]} | {u["cat"] for u in res["unmatched"]}
    rows = [r for r in (prev.get("items") or []) if r.get("cat") not in cats] + res["rows"]
    rows.sort(key=lambda r: r["net_margin_krw"], reverse=True)
    for i, r in enumerate(rows, 1):
        r["rank"] = i
    unmatched = [u for u in (prev.get("unmatched") or []) if u.get("cat") not in cats] + res["unmatched"]
    seen = {(s.get("key"), s.get("scope")) for s in res["statuses"]}
    statuses = [s for s in (prev.get("sources") or []) if (s.get("key"), s.get("scope")) not in seen] \
        + res["statuses"]
    by_cat: dict[str, dict] = {}
    for r in rows:
        c = by_cat.setdefault(r["cat"], {"items": 0, "positive": 0, "best": -10 ** 12})
        c["items"] += 1
        if r["net_margin_krw"] > 0:
            c["positive"] += 1
        c["best"] = max(c["best"], r["net_margin_krw"])
    for c in by_cat.values():
        if c["best"] == -10 ** 12:
            c["best"] = 0
    return {"rows": rows, "unmatched": unmatched, "statuses": statuses, "by_cat": by_cat,
            "counts": {"items": all_items, "matched": len(rows), "unmatched": len(unmatched),
                       "positive": sum(1 for r in rows if r["net_margin_krw"] > 0)}}


def run(top_n: int = 15, only: str = "", limit: int = 0, dry_run: bool = False,
        cfg: dict | None = None, items_path: str = CONFIG_PATH) -> dict:
    """resell_scanner.py 에서도 부른다. 리포트를 쓰고 결과 dict 를 돌려준다."""
    with open(items_path, encoding="utf-8") as f:
        gcfg = json.load(f)
    items = gcfg["items"]
    if only:
        cats = {c.strip() for c in only.split(",") if c.strip()}
        items = [it for it in items if it["cat"] in cats]
    if limit:
        items = items[:limit]

    cfg = cfg or calc.load_config()
    cache = os.path.join(REPO_ROOT, ".cache", "fx.json")
    fx = calc.fetch_fx(cfg, cache)
    cfg = dict(cfg)
    cfg["_usd_krw"] = fx["usd_krw"]
    cfg["_jpy_krw"] = fx["jpy_krw"]
    cfg["_fx"] = calc.fx_map(fx)

    now = datetime.now(KST)
    day = now.strftime("%Y-%m-%d")
    print(f"[global] {day} · {len(items)}개 품목 · USD/KRW {fx['usd_krw']:,.2f}", flush=True)

    res = scan(items, cfg, verbose=True)
    part_cats = {c.strip() for c in only.split(",") if c.strip()} if only else set()
    if part_cats:
        latest = os.path.join(OUT_DIR, "global-latest.json")
        if os.path.exists(latest):
            try:
                with open(latest, encoding="utf-8") as f:
                    prev = json.load(f)
                if prev.get("date") == day and prev.get("items"):
                    res = _merge_partial(prev, res, len(gcfg["items"]))
                    print(f"[global] 이전 결과와 합침 → 매칭 {res['counts']['matched']}개", flush=True)
            except Exception as e:  # noqa: BLE001
                print(f"[global] 이전 결과 합치기 실패({e}) — 이번 카테고리만 기록", flush=True)
    md = render_md(day, now, fx, cfg, res, top_n)
    payload = build_payload(day, now, fx, cfg, res)
    payload["config_gcfg"] = gcfg.get("scan") or {}

    if dry_run:
        print(md)
        return payload

    os.makedirs(OUT_DIR, exist_ok=True)
    with open(os.path.join(OUT_DIR, f"global-{day}.md"), "w", encoding="utf-8") as f:
        f.write(md)
    for name in (f"global-{day}.json", "global-latest.json"):
        with open(os.path.join(OUT_DIR, name), "w", encoding="utf-8") as f:
            json.dump(payload, f, ensure_ascii=False, indent=1)

    print(f"[global] 매칭 {res['counts']['matched']}/{res['counts']['items']}개"
          f" · 플러스 {res['counts']['positive']}개 · 상위:", flush=True)
    for r in res["rows"][:3]:
        print(f"   - {r['name_ko'][:26]} {won(r['net_margin_krw'])} (ROI {r['roi_pct']:+.1f}%)", flush=True)
    print(f"[global] 리포트: reports/resell-margin/global-{day}.md", flush=True)
    return payload


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--top", type=int, default=15)
    ap.add_argument("--only", default="", help="카테고리(쉼표): electronics,camping,household,lego,figure,lux")
    ap.add_argument("--limit", type=int, default=0, help="앞에서 N개만")
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args()
    run(top_n=args.top, only=args.only, limit=args.limit, dry_run=args.dry_run)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
