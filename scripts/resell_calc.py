#!/usr/bin/env python3
"""
resell_calc.py — 해외 구매 → 국내 판매 순마진 계산
==================================================

계산 순서
  1) 구매 원가   해외 판매가 × 환율 × (1 + 해외결제 카드 수수료)
  2) 국제 배송   배대지 무게 구간 요율(원산지별) + 취급 수수료
  3) 관부가세    물품가격이 면세 한도(미국 $200 / 그 외 $150)를 넘을 때만
                 관세(품목별 8~13%) + 부가세 10%(관세 포함 과세가격 기준) + 통관 수수료
                 가방·시계가 200만 원을 넘으면 개별소비세 20%(초과분) + 교육세 30%도 붙는다.
  4) 국내 정산   판매가 × (1 - 플랫폼 수수료) - 검수/정산비 - 국내 택배비
  5) 순마진      정산액 - (구매 원가 + 국제 배송 + 관부가세)
  6) ROI         순마진 ÷ 투입 원가 × 100

모든 금액 단위는 원(KRW). 통화는 USD·JPY·EUR·GBP·CAD·SEK를 지원하고, 환율은 실시간 API
실패 시 설정값으로 대체하며, 어느 쪽을 썼는지 결과에 남긴다.
"""
from __future__ import annotations

import json
import os
import time
import urllib.error
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
CONFIG_PATH = os.path.join(HERE, "resell_config.json")
UA = "Mozilla/5.0 (compatible; pickle-resell-scanner/1.0)"


# ---------------------------------------------------------------------------
# 설정
# ---------------------------------------------------------------------------
def load_config(path: str | None = None) -> dict:
    with open(path or CONFIG_PATH, "r", encoding="utf-8") as f:
        return json.load(f)


# ---------------------------------------------------------------------------
# 환율
# ---------------------------------------------------------------------------
def _get_json(url: str, timeout: int = 20) -> dict | None:
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return json.loads(r.read().decode("utf-8", "replace"))
    except (urllib.error.URLError, urllib.error.HTTPError, TimeoutError, ValueError):
        return None


def fetch_fx(cfg: dict, cache_path: str | None = None) -> dict:
    """USD/KRW, JPY/KRW 환율. 실시간 소스 우선, 실패 시 설정값.

    반환: {"usd_krw", "jpy_krw", "source", "date", "live"}
    """
    fx_cfg = cfg.get("fx", {})
    usd_fb = float(fx_cfg.get("usd_krw_fallback", 1350.0))
    jpy_fb = float(fx_cfg.get("jpy_krw_fallback", 8.6))
    fallbacks = {
        "EUR": float(fx_cfg.get("eur_krw_fallback", 1550.0)),
        "GBP": float(fx_cfg.get("gbp_krw_fallback", 1800.0)),
        "CAD": float(fx_cfg.get("cad_krw_fallback", 980.0)),
        "SEK": float(fx_cfg.get("sek_krw_fallback", 140.0)),
    }
    cache_min = int(fx_cfg.get("cache_minutes", 360))

    if cache_path and os.path.exists(cache_path):
        try:
            with open(cache_path, "r", encoding="utf-8") as f:
                cached = json.load(f)
            val = cached.get("value") or {}
            # 통화가 늘었을 때 예전 캐시(USD·JPY만 있음)를 그대로 쓰면 엉뚱한 환율로 계산된다.
            has_all = all(val.get(c) for c in ("usd_krw", "jpy_krw", "EUR", "GBP"))
            if has_all and time.time() - cached.get("ts", 0) < cache_min * 60:
                return val
        except Exception:
            pass

    value = {"usd_krw": usd_fb, "jpy_krw": jpy_fb, **fallbacks,
             "source": "설정값(실시간 조회 실패)", "date": "", "live": False}

    # 1순위: open.er-api.com (하루 1회 갱신, 키 불필요)
    d = _get_json("https://open.er-api.com/v6/latest/USD")
    if d and d.get("result") == "success" and d.get("rates", {}).get("KRW"):
        usd = float(d["rates"]["KRW"])
        rates = d.get("rates") or {}
        jpy_per_usd = float(rates.get("JPY") or 0) or None
        value = {
            "usd_krw": round(usd, 2),
            "jpy_krw": round(usd / jpy_per_usd, 4) if jpy_per_usd else jpy_fb,
            **{c: (round(usd / float(rates[c]), 2) if rates.get(c) else fb)
               for c, fb in fallbacks.items()},
            "source": "open.er-api.com",
            "date": str(d.get("time_last_update_utc", ""))[:16],
            "live": True,
        }
    else:
        # 2순위: frankfurter (ECB 기준)
        d = _get_json("https://api.frankfurter.app/latest?from=USD&to=KRW,JPY,EUR,GBP,CAD,SEK")
        if d and d.get("rates", {}).get("KRW"):
            usd = float(d["rates"]["KRW"])
            rates = d.get("rates") or {}
            jpy_per_usd = float(rates.get("JPY") or 0) or None
            value = {
                "usd_krw": round(usd, 2),
                "jpy_krw": round(usd / jpy_per_usd, 4) if jpy_per_usd else jpy_fb,
                "source": "api.frankfurter.app(ECB)",
                "date": str(d.get("date", "")),
                "live": True,
            }
            # frankfurter 는 EUR 기준 환율만 주므로 EUR 교차로 나머지를 만든다.
            eur_usd = float(rates.get("EUR") or 0)      # 1 EUR = eur_usd USD
            if eur_usd:
                usd_per_eur = 1 / eur_usd
                value["EUR"] = round(usd * usd_per_eur, 2)
                for c in ("GBP", "CAD", "SEK"):
                    if rates.get(c):
                        # rates[c] = 1 USD 당 c 통화 → 1 c = usd / rates[c] 원
                        value[c] = round(usd / float(rates[c]), 2)
            for c, fb in fallbacks.items():
                value.setdefault(c, fb)

    if cache_path:
        try:
            os.makedirs(os.path.dirname(cache_path), exist_ok=True)
            with open(cache_path, "w", encoding="utf-8") as f:
                json.dump({"ts": time.time(), "value": value}, f, ensure_ascii=False)
        except Exception:
            pass
    return value


# ---------------------------------------------------------------------------
# 통화 → 원 환율 맵 (스캐너가 cfg["_fx"] 로 넘긴다)
# ---------------------------------------------------------------------------
def fx_map(fx: dict) -> dict:
    m = {"USD": float(fx.get("usd_krw") or 0), "JPY": float(fx.get("jpy_krw") or 0)}
    for c in ("EUR", "GBP", "CAD", "SEK"):
        if fx.get(c):
            m[c] = float(fx[c])
    return {k: v for k, v in m.items() if v > 0}


# ---------------------------------------------------------------------------
# 국제 배송비
# ---------------------------------------------------------------------------
def intl_shipping_krw(origin: str, weight_kg: float, cfg: dict) -> int:
    table = cfg["shipping_international"].get(origin) or cfg["shipping_international"]["US"]
    w = max(weight_kg, float(table.get("min_billable_kg", 0.5)))
    cost = None
    for max_kg, krw in table["tiers"]:
        if w <= float(max_kg):
            cost = int(krw)
            break
    if cost is None:
        last_kg, last_krw = table["tiers"][-1]
        cost = int(last_krw) + int((w - float(last_kg)) * float(table.get("over_10kg_per_kg_krw", 5000)))
    return cost + int(table.get("handling_krw", 0))


# ---------------------------------------------------------------------------
# 관부가세
# ---------------------------------------------------------------------------
def duty_and_vat(goods_krw: float, intl_ship_krw: float, origin: str,
                 item_type: str, cfg: dict) -> dict:
    """물품가격 기준 면세 한도 판정 후 관세·부가세·통관 수수료."""
    dcfg = cfg["duty"]
    limit_usd = float(dcfg["de_minimis_usd"].get(origin, dcfg["de_minimis_usd"]["OTHER"]))
    limit_krw = limit_usd * float(cfg["_usd_krw"])
    rate = float(dcfg["duty_rate_pct"].get(item_type, dcfg["duty_rate_pct"]["default"]))
    taxable = goods_krw > limit_krw

    ict = edu = 0
    ict_cfg = dcfg.get("individual_tax") or {}
    ict_types = set(ict_cfg.get("item_types") or [])
    ict_threshold = float(ict_cfg.get("threshold_krw") or 0)

    duty = vat = 0
    if taxable:
        # 과세가격 = 물품가격 + 국제 운임(보험료는 생략)
        base = goods_krw + intl_ship_krw
        duty = round(base * rate / 100)
        # 개별소비세: 고급 가방·시계는 (과세가격 + 관세 - 기준가격 200만원)의 20%,
        # 그 30%가 교육세로 더 붙는다(개별소비세법 제1조·교육세법).
        if item_type in ict_types and ict_threshold > 0:
            excess = base + duty - ict_threshold
            if excess > 0:
                ict = round(excess * float(ict_cfg.get("rate_pct", 20)) / 100)
                edu = round(ict * float(ict_cfg.get("education_pct", 30)) / 100)
        vat = round((base + duty + ict + edu) * float(dcfg["vat_pct"]) / 100)
    fee = int(dcfg.get("customs_fee_krw", 0)) if (taxable or not dcfg.get("customs_fee_applies_only_when_taxed", True)) else 0

    return {
        "limit_usd": limit_usd,
        "limit_krw": round(limit_krw),
        "duty_rate_pct": rate,
        "taxable": taxable,
        "duty_krw": int(duty),
        "individual_tax_krw": int(ict),
        "education_tax_krw": int(edu),
        "individual_tax_threshold_krw": int(ict_threshold),
        "vat_krw": int(vat),
        "customs_fee_krw": int(fee),
        "total_krw": int(duty + ict + edu + vat + fee),
    }


# ---------------------------------------------------------------------------
# 국내 판매 정산
# ---------------------------------------------------------------------------
def settle(sell_price_krw: float, channel: str, cfg: dict) -> dict:
    ch = cfg["sell"]["channels"].get(channel) or cfg["sell"]["channels"]["resell"]
    fee = round(sell_price_krw * float(ch["fee_pct"]) / 100)
    inspection = int(ch.get("inspection_fee_krw", 0))
    shipping = int(ch.get("shipping_krw", 0))
    net = round(sell_price_krw) - fee - inspection - shipping
    return {
        "channel": channel,
        "channel_label": ch.get("label", channel),
        "fee_pct": float(ch["fee_pct"]),
        "fee_krw": fee,
        "inspection_fee_krw": inspection,
        "domestic_shipping_krw": shipping,
        "settlement_krw": net,
    }


# ---------------------------------------------------------------------------
# 통합 계산
# ---------------------------------------------------------------------------
def compute(*, price_local: float, currency: str, origin: str, item_type: str,
            weight_kg: float | None, domestic_price_krw: float, cfg: dict,
            channel: str | None = None, sell_price_krw: float | None = None) -> dict:
    """한 상품의 구매→판매 순마진을 계산한다.

    sell_price_krw 를 주면 그 값을 판매가로 쓰고, 없으면 국내 시세에서
    설정된 리셀 할인율만큼 깎아 판매가를 만든다.
    """
    fx = (cfg.get("_fx") or {}).get(currency) or (cfg["_usd_krw"] if currency == "USD" else cfg["_jpy_krw"])
    weight = float(weight_kg if weight_kg else cfg["weight_kg_by_type"].get(item_type, 0.7))
    card_fee_pct = float(cfg.get("card_fx_fee_pct", 1.5))

    buy_krw = round(price_local * fx)
    card_fee = round(buy_krw * card_fee_pct / 100)
    intl_ship = intl_shipping_krw(origin, weight, cfg)
    customs = duty_and_vat(buy_krw, intl_ship, origin, item_type, cfg)

    channel = channel or cfg["sell"].get("channel", "resell")
    if sell_price_krw is None:
        discount = float(cfg["sell"].get("resale_discount_pct", 0)) / 100
        sell_price_krw = round(domestic_price_krw * (1 - discount))

    st = settle(sell_price_krw, channel, cfg)
    invested = buy_krw + card_fee + intl_ship + customs["total_krw"]
    margin = st["settlement_krw"] - invested
    roi = (margin / invested * 100) if invested else 0.0

    return {
        "price_local": round(float(price_local), 2),
        "currency": currency,
        "fx_rate": fx,
        "weight_kg": round(weight, 2),
        "buy_krw": buy_krw,
        "card_fee_krw": card_fee,
        "intl_shipping_krw": intl_ship,
        "customs_limit_usd": customs["limit_usd"],
        "customs_limit_krw": customs["limit_krw"],
        "customs_duty_rate_pct": customs["duty_rate_pct"],
        "customs_taxable": customs["taxable"],
        "customs_duty_krw": customs["duty_krw"],
        "customs_individual_tax_krw": customs["individual_tax_krw"],
        "customs_education_tax_krw": customs["education_tax_krw"],
        "customs_individual_tax_threshold_krw": customs["individual_tax_threshold_krw"],
        "customs_vat_krw": customs["vat_krw"],
        "customs_fee_krw": customs["customs_fee_krw"],
        "customs_total_krw": customs["total_krw"],
        "invested_krw": invested,
        "domestic_price_krw": round(float(domestic_price_krw)),
        "sell_price_krw": round(float(sell_price_krw)),
        "settlement_krw": st["settlement_krw"],
        "sell_fee_krw": st["fee_krw"],
        "domestic_shipping_krw": st["domestic_shipping_krw"],
        "inspection_fee_krw": st["inspection_fee_krw"],
        "sell_channel": st["channel_label"],
        "net_margin_krw": int(margin),
        "roi_pct": round(roi, 1),
        "highlight": margin >= int(cfg.get("highlight_min_margin_krw", 20000)),
    }
