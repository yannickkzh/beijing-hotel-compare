"""
将 data/beijing_rate_parity_samples.csv 聚合生成轻量级 docs/panel_summary.json（阶段 B 硕士级统计增强版）。
包含：
  - 全局 KPI：N、天数、样本酒店数、Mean / Median / Q1 / Q3 / IQR / Max Undercut %、>5% 严重破价率
  - 渠道最低价胜率（Major OTA / Official Direct / Wholesaler Meta）
  - 分组对比：ranking_source（Dual_Top / TripAdvisor_Top / Ctrip_Top）与 brand_type（International / Domestic / Independent）
  - Top 15 破价最严重酒店（Min / Median / Max 区间对比）
  - 境内外价格围栏与含税口径校准（data/domestic_vs_inbound_audit.csv）
  - 自动生成研究简报 research_brief（含中英双语 exec_summary_en / exec_summary_zh）
"""
import csv
import json
import statistics
from collections import Counter, defaultdict
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List
from urllib.parse import parse_qs, quote, urlencode, urlparse, urlunparse

ROOT_DIR = Path(__file__).resolve().parent.parent
CSV_PATH = ROOT_DIR / "data" / "beijing_rate_parity_samples.csv"
COHORT_PATH = ROOT_DIR / "data" / "top50_cohort.csv"
DEEP_LINKS_PATH = ROOT_DIR / "data" / "sample_deep_links.json"
AUDIT_CSV_PATH = ROOT_DIR / "data" / "domestic_vs_inbound_audit.csv"
OUT_JSON = ROOT_DIR / "docs" / "panel_summary.json"
_CST = timezone(timedelta(hours=8))


MAJOR_OTA_NAMES = {
    "booking.com", "booking", "trip.com", "ctrip", "ctrip.com",
    "agoda", "agoda.com", "expedia", "expedia.com", "hotels.com",
}
MAJOR_OTA_CODES = {
    "bookingcom", "ctripta", "ctrip", "agoda", "expedia", "hotelscom", "hotelscom2",
}

OFFICIAL_DIRECT_NAMES = {
    "official site", "hoteljen.com", "ihg", "ritzcarlton.com", "jw marriott",
    "the peninsula", "bvlgari", "waldorf astoria", "fourseasons.com", "stregis.com",
    "renaissance hotels", "shangri-la.com", "sofitel", "hilton", "westin.com",
    "radissonhotels.com", "marriott.com", "hyatt.com", "mandarinoriental.com",
    "rosewoodhotels.com", "accor.com", "all.accor.com", "kempinski.com", "aman.com",
    "parkhyatt.com", "grandhyatt.com", "intercontinental.com",
}
OFFICIAL_DIRECT_CODES = {
    "shangri-lahotels", "sabrehotels", "ihg", "marriott1", "marriott", "derbysoft",
    "hiltonapac", "hilton", "accor", "rezidor", "wihp", "hyatt", "mandarinoriental",
    "fourseasons", "rosewood", "kempinski", "peninsula",
}

WHOLESALER_META_NAMES = {
    "stayforlong", "stayforlong.com", "prestigia", "prestigia.com",
    "zenhotels", "zenhotels.com", "vio", "vio.com", "ticati", "ticati.com",
    "super.com", "traveluro", "destinia", "destinia.com",
    "tripadvisor", "tripadvisor.com", "algotels", "roomdi", "splitty", "snaptravel",
}
WHOLESALER_META_CODES = {
    "stayforlong", "prestigia", "zenhotels", "vio", "ticati",
    "super", "traveluro", "destinia", "tripadvisor", "algotels", "roomdi", "splitty",
}

_WARNED_UNKNOWN_VENDORS: set = set()


def classify_channel(vendor_name: str, vendor_code: str = "") -> str:
    """严格基于精确白名单集合分类渠道，杜绝子串误匹配（如 hotels.com 误伤 zenhotels.com / radissonhotels.com）。"""
    vn = (vendor_name or "").strip().lower()
    vc = (vendor_code or "").strip().lower()
    if vn in OFFICIAL_DIRECT_NAMES or vc in OFFICIAL_DIRECT_CODES:
        return "Official / Direct"
    if vn in MAJOR_OTA_NAMES or vc in MAJOR_OTA_CODES:
        return "Major OTA"
    if vn in WHOLESALER_META_NAMES or vc in WHOLESALER_META_CODES:
        return "Wholesaler / Meta"
    key = (vn, vc)
    if key not in _WARNED_UNKNOWN_VENDORS:
        _WARNED_UNKNOWN_VENDORS.add(key)
        print(f"[WARN] Unknown vendor encountered -> vendor_name={vendor_name!r}, vendor_code={vendor_code!r} (classified as 'Other / Meta')")
    return "Other / Meta"


def _parity_badge(undercut_pct: float) -> str:
    if undercut_pct < 2.0:
        return "in_parity"
    if undercut_pct <= 5.0:
        return "minor_variance"
    return "severe_leakage"


def _calc_dist_stats(vals: List[float]) -> Dict[str, float]:
    """计算稳健分布统计（兼容 n < 4 小样本，绝不返回 NaN）。"""
    if not vals:
        return {"n": 0, "mean": 0.0, "median": 0.0, "q1": 0.0, "q3": 0.0, "iqr": 0.0, "min": 0.0, "max": 0.0}
    s = sorted(float(v) for v in vals)
    n = len(s)
    mean_v = statistics.mean(s)
    med_v = statistics.median(s)
    if n >= 4:
        qs = statistics.quantiles(s, n=4, method="inclusive")
        q1_v, q3_v = qs[0], qs[2]
    else:
        q1_v, q3_v = s[0], s[-1]
    return {
        "n": n,
        "mean": round(mean_v, 1),
        "median": round(med_v, 1),
        "q1": round(q1_v, 1),
        "q3": round(q3_v, 1),
        "iqr": round(max(0.0, q3_v - q1_v), 1),
        "min": round(s[0], 1),
        "max": round(s[-1], 1),
    }


def _load_cohort_map() -> Dict[str, Dict[str, str]]:
    if not COHORT_PATH.exists():
        return {}
    with COHORT_PATH.open("r", encoding="utf-8-sig", newline="") as f:
        return {r["hotel_key"].strip(): r for r in csv.DictReader(f) if (r.get("hotel_key") or "").strip()}


def _load_deep_links() -> Dict[str, Any]:
    if not DEEP_LINKS_PATH.exists():
        return {}
    try:
        return json.loads(DEEP_LINKS_PATH.read_text(encoding="utf-8"))
    except Exception:
        return {}


def _load_audit_rows() -> List[Dict[str, Any]]:
    if not AUDIT_CSV_PATH.exists():
        return []
    with AUDIT_CSV_PATH.open("r", encoding="utf-8-sig", newline="") as f:
        lines = [line for line in f if line.strip() and not line.lstrip().startswith("#")]
    if len(lines) <= 1:
        return []
    return [dict(r) for r in csv.DictReader(lines)]


def _append_platform_dates(base_url: str, platform: str, checkin: str, checkout: str) -> str:
    """Append platform-specific check-in/check-out parameters to a clean base hotel URL."""
    parsed = urlparse(base_url.strip())
    qs = parse_qs(parsed.query, keep_blank_values=True)
    if platform == "booking":
        qs["checkin"] = [checkin]
        qs["checkout"] = [checkout]
        qs.setdefault("group_adults", ["2"])
        qs.setdefault("no_rooms", ["1"])
        qs.setdefault("selected_currency", ["CNY"])
    elif platform == "trip_com":
        qs["checkIn"] = [checkin]
        qs["checkOut"] = [checkout]
        qs.setdefault("curr", ["CNY"])
    elif platform == "agoda":
        try:
            los = max(1, (datetime.strptime(checkout, "%Y-%m-%d") - datetime.strptime(checkin, "%Y-%m-%d")).days)
        except Exception:
            los = 1
        qs["checkIn"] = [checkin]
        qs["los"] = [str(los)]
        qs.setdefault("rooms", ["1"])
        qs.setdefault("adults", ["2"])
        qs.setdefault("currencyCode", ["CNY"])
    new_query = urlencode(qs, doseq=True)
    return urlunparse(parsed._replace(query=new_query))


def _build_channel_url(vendor_name: str, hotel_en: str, hotel_key: str, checkin: str, checkout: str, deep_links: Dict[str, Any]) -> tuple[str, bool]:
    dl = deep_links.get(hotel_key, {})
    v_low = vendor_name.lower()
    kw = quote(hotel_en, safe="")
    if "booking" in v_low:
        base = (dl.get("booking") or "").strip()
        if base:
            return (_append_platform_dates(base, "booking", checkin, checkout), True)
        return (
            f"https://www.booking.com/searchresults.zh-cn.html?ss={kw}&checkin={checkin}&checkout={checkout}&group_adults=2&no_rooms=1&selected_currency=CNY",
            False,
        )
    if "trip.com" in v_low or "ctrip" in v_low:
        base = (dl.get("trip_com") or "").strip()
        if base:
            return (_append_platform_dates(base, "trip_com", checkin, checkout), True)
        return (
            f"https://www.trip.com/hotels/list?city=1&cityName=Beijing&checkIn={checkin}&checkOut={checkout}&keyword={kw}&curr=CNY",
            False,
        )
    if "agoda" in v_low:
        base = (dl.get("agoda") or "").strip()
        if base:
            return (_append_platform_dates(base, "agoda", checkin, checkout), True)
        return (
            f"https://www.agoda.com/zh-cn/search?city=16440&checkIn={checkin}&checkOut={checkout}&rooms=1&adults=2&textToSearch={kw}&currencyCode=CNY",
            False,
        )
    return (
        (dl.get("tripadvisor") or "").strip() or f"https://www.tripadvisor.com/Hotel_Review-{hotel_key}.html",
        True,
    )


def build_summary() -> Dict[str, Any]:
    cohort_map = _load_cohort_map()
    deep_links = _load_deep_links()
    audit_rows = _load_audit_rows()

    rows: List[Dict[str, Any]] = []
    if CSV_PATH.exists():
        with CSV_PATH.open("r", encoding="utf-8-sig", newline="") as f:
            for r in csv.DictReader(f):
                try:
                    price = float(r.get("total_cny") or r.get("rate_cny") or 0)
                except (ValueError, TypeError):
                    continue
                if price <= 0:
                    continue
                sampled_at = (r.get("sampled_at") or "").strip()
                if not sampled_at:
                    continue
                hk = (r.get("hotel_key") or "").strip()
                meta = cohort_map.get(hk, {})
                r["_price"] = price
                r["_sample_date"] = sampled_at[:10]
                r["_lead"] = int(r.get("lead_days") or 1)
                # 始终按最新精确白名单重算渠道分类，防止历史 CSV 中旧规则误标残留
                r["_cat"] = classify_channel(
                    r.get("vendor_name", ""), r.get("vendor_code", "")
                )
                r["_ranking_source"] = (r.get("ranking_source") or "").strip() or meta.get("ranking_source", "Unclassified")
                r["_brand_type"] = (r.get("brand_type") or "").strip() or meta.get("brand_type", "Unclassified")
                r["_zh"] = (r.get("hotel_zh") or "").strip() or meta.get("name_zh", r.get("hotel_en", ""))
                r["_en"] = (r.get("hotel_en") or "").strip() or meta.get("name_en", "")
                rows.append(r)

    if not rows:
        return {"generated_at": datetime.now(_CST).isoformat(timespec="seconds"), "kpis": {"observations": 0}, "latest_matrix": []}

    groups: Dict[tuple, List[Dict[str, Any]]] = defaultdict(list)
    for r in rows:
        groups[(r["_sample_date"], r["hotel_key"], r["_lead"])].append(r)

    win_counter: Counter = Counter()
    win_category: Dict[str, str] = {}
    undercuts_all: List[float] = []
    undercut_count = 0
    total_group_obs = 0

    daily_by_tier: Dict[str, Dict[str, List[float]]] = defaultdict(lambda: defaultdict(list))
    lead_by_tier: Dict[str, Dict[int, List[float]]] = defaultdict(lambda: defaultdict(list))
    tier_disparities: Dict[str, List[float]] = defaultdict(list)
    ranking_undercuts: Dict[str, List[float]] = defaultdict(list)
    brand_undercuts: Dict[str, List[float]] = defaultdict(list)
    hotel_undercuts: Dict[str, Dict[str, Any]] = {}

    sample_dates = sorted({r["_sample_date"] for r in rows})
    latest_date = sample_dates[-1]
    latest_sampled_at = max(r["sampled_at"] for r in rows)

    group_records = []
    for (s_date, h_key, lead), g_rows in groups.items():
        vendor_best: Dict[str, Dict[str, Any]] = {}
        for r in g_rows:
            vn = r["vendor_name"]
            if vn not in vendor_best or r["_price"] < vendor_best[vn]["_price"]:
                vendor_best[vn] = r
        offers = sorted(vendor_best.values(), key=lambda x: x["_price"])
        if len(offers) < 2:
            continue

        lowest = offers[0]
        highest = offers[-1]
        major_prices = [o["_price"] for o in offers if o["_cat"] == "Major OTA"]
        benchmark = statistics.median(major_prices) if major_prices else statistics.median(o["_price"] for o in offers)
        if benchmark <= 0:
            continue

        # 统一非负口径：undercut_pct >= 0 表示相对基准价的破价幅度
        undercut_pct = round(max(0.0, (benchmark - lowest["_price"]) / benchmark * 100.0), 2)
        spread_pct = round((highest["_price"] - lowest["_price"]) / highest["_price"] * 100.0, 2)

        win_counter[lowest["vendor_name"]] += 1
        win_category[lowest["vendor_name"]] = lowest["_cat"]
        undercuts_all.append(undercut_pct)
        total_group_obs += 1
        if undercut_pct > 5.0:
            undercut_count += 1

        tier = lowest["tier"]
        rsrc = lowest["_ranking_source"]
        btype = lowest["_brand_type"]

        daily_by_tier[s_date][tier].append(spread_pct)
        lead_by_tier[tier][lead].append(spread_pct)
        tier_disparities[tier].append(spread_pct)
        if rsrc != "Unclassified":
            ranking_undercuts[rsrc].append(undercut_pct)
        if btype != "Unclassified":
            brand_undercuts[btype].append(undercut_pct)

        h_entry = hotel_undercuts.setdefault(h_key, {
            "hotel_key": h_key, "hotel_zh": lowest["_zh"], "hotel_en": lowest["_en"],
            "tier": tier, "ranking_source": rsrc, "brand_type": btype, "vals": [],
        })
        h_entry["vals"].append(undercut_pct)

        group_records.append((s_date, h_key, lead, offers, lowest, highest, benchmark, undercut_pct, spread_pct))

    global_stats = _calc_dist_stats(undercuts_all)
    total_wins = sum(win_counter.values()) or 1
    channel_win_rates = [
        {"channel": ch, "category": win_category[ch], "wins": cnt, "win_rate_pct": round(cnt / total_wins * 100.0, 1)}
        for ch, cnt in win_counter.most_common()
    ]

    tiers_present = sorted({r["tier"] for r in rows})
    daily_trend = []
    for d in sample_dates:
        entry: Dict[str, Any] = {"date": d}
        all_vals = []
        for t in tiers_present:
            vals = daily_by_tier[d].get(t, [])
            entry[t] = round(statistics.mean(vals), 1) if vals else None
            all_vals.extend(vals)
        entry["Overall"] = round(statistics.mean(all_vals), 1) if all_vals else 0.0
        daily_trend.append(entry)

    lead_time_comparison = [
        {
            "tier": t,
            "t1_avg_spread_pct": round(statistics.mean(lead_by_tier[t][1]), 1) if lead_by_tier[t].get(1) else 0.0,
            "t7_avg_spread_pct": round(statistics.mean(lead_by_tier[t][7]), 1) if lead_by_tier[t].get(7) else 0.0,
        }
        for t in tiers_present
    ]

    ranking_source_summary = [
        {"group": g, **_calc_dist_stats(v)}
        for g, v in sorted(ranking_undercuts.items(), key=lambda x: -statistics.median(x[1]))
    ]
    brand_type_summary = [
        {"group": g, **_calc_dist_stats(v)}
        for g, v in sorted(brand_undercuts.items(), key=lambda x: -statistics.median(x[1]))
    ]

    hotel_dist_list = []
    for h_entry in hotel_undercuts.values():
        st = _calc_dist_stats(h_entry["vals"])
        hotel_dist_list.append({
            "hotel_key": h_entry["hotel_key"],
            "hotel_zh": h_entry["hotel_zh"],
            "hotel_en": h_entry["hotel_en"],
            "tier": h_entry["tier"],
            "ranking_source": h_entry["ranking_source"],
            "brand_type": h_entry["brand_type"],
            **st,
        })
    hotel_dist_list.sort(key=lambda x: (-x["median"], -x["max"]))
    top15_undercut = hotel_dist_list[:15]

    tier_summary = [
        {"tier": t, "avg_spread_pct": round(statistics.mean(vals), 1), "sample_count": len(vals)}
        for t, vals in sorted(tier_disparities.items(), key=lambda x: -statistics.mean(x[1]))
        if vals
    ]

    latest_matrix = []
    for (s_date, h_key, lead, offers, lowest, highest, benchmark, undercut_pct, spread_pct) in group_records:
        if s_date != latest_date:
            continue
        formatted_offers = []
        for o in offers:
            url, is_exact = _build_channel_url(o["vendor_name"], o["_en"], h_key, o["checkin"], o["checkout"], deep_links)
            delta_pct = round((o["_price"] - benchmark) / benchmark * 100.0, 1)
            formatted_offers.append({
                "vendor": o["vendor_name"],
                "category": o["_cat"],
                "price": round(o["_price"], 0),
                "has_tax": o.get("has_tax") == "yes",
                "delta_vs_benchmark_pct": delta_pct,
                "url": url,
                "is_exact": is_exact,
            })
        latest_matrix.append({
            "hotel_zh": lowest["_zh"],
            "hotel_en": lowest["_en"],
            "hotel_key": h_key,
            "tier": lowest["tier"],
            "ranking_source": lowest["_ranking_source"],
            "brand_type": lowest["_brand_type"],
            "lead_days": lead,
            "checkin": lowest["checkin"],
            "checkout": lowest["checkout"],
            "benchmark_price": round(benchmark, 0),
            "lowest_vendor": lowest["vendor_name"],
            "lowest_category": lowest["_cat"],
            "lowest_price": round(lowest["_price"], 0),
            "highest_price": round(highest["_price"], 0),
            "spread_pct": spread_pct,
            "undercut_pct": undercut_pct,
            "parity_flag": _parity_badge(undercut_pct),
            "offers": formatted_offers,
        })
    latest_matrix.sort(key=lambda x: (x["lead_days"], -x["undercut_pct"]))

    undercut_rate = round(undercut_count / total_group_obs * 100.0, 1) if total_group_obs else 0.0
    wholesaler_wins = sum(c["wins"] for c in channel_win_rates if c["category"] == "Wholesaler / Meta")
    wholesaler_win_share = round(wholesaler_wins / total_wins * 100.0, 1)
    unique_hotels = sorted({r["hotel_key"] for r in rows})
    top_channel = channel_win_rates[0]["channel"] if channel_win_rates else "N/A"
    top_channel_pct = channel_win_rates[0]["win_rate_pct"] if channel_win_rates else 0.0
    most_volatile_tier = tier_summary[0]["tier"] if tier_summary else "N/A"
    most_volatile_pct = tier_summary[0]["avg_spread_pct"] if tier_summary else 0.0

    exec_summary_en = (
        f"Across {len(unique_hotels)} Beijing benchmark hotels ({len(rows)} channel-rate quotes over {len(sample_dates)} day(s)), "
        f"median undercut vs. Major OTA benchmark is {global_stats['median']:.1f}% (IQR: {global_stats['iqr']:.1f} pp, "
        f"P25–P75: {global_stats['q1']:.1f}%–{global_stats['q3']:.1f}%, Max: {global_stats['max']:.1f}%). "
        f"Severe leakage (>5%) occurs in {undercut_rate:.1f}% of observations, with secondary wholesalers accounting for {wholesaler_win_share:.1f}% of lowest-rate wins."
    )
    exec_summary_zh = (
        f"基于北京 {len(unique_hotels)} 家标杆酒店（累计 {len(rows)} 条真实报价、覆盖 {len(sample_dates)} 天），"
        f"相对主流 OTA 中位数基准的破价中位数为 {global_stats['median']:.1f}%（四分位距 IQR: {global_stats['iqr']:.1f} pp，"
        f"P25–P75: {global_stats['q1']:.1f}%–{global_stats['q3']:.1f}%，极值 Max: {global_stats['max']:.1f}%）。"
        f"严重破价（>5%）占比 {undercut_rate:.1f}%，批发商/元搜索渠道占最低价胜率的 {wholesaler_win_share:.1f}%。"
    )

    research_brief = {
        "title": "Cross-Channel Rate Parity & Wholesaler Leakage in Beijing's Top 50 Hotel Market",
        "subtitle": f"Empirical Evidence from an Automated Longitudinal Panel ({sample_dates[0]} to {latest_date})",
        "author": "Yukun Zhang (Yannick) · BSc in Hospitality Management, Beijing Hospitality Institute",
        "exec_summary_en": exec_summary_en,
        "exec_summary_zh": exec_summary_zh,
        "abstract": exec_summary_en,
        "findings": [
            f"Right-skewed undercut distribution: Mean ({global_stats['mean']:.1f}%) vs. Median ({global_stats['median']:.1f}%), IQR {global_stats['iqr']:.1f} pp, Max {global_stats['max']:.1f}%.",
            f"Leading lowest-rate channel: {top_channel} captured {top_channel_pct:.1f}% of all lowest-rate wins.",
            f"Wholesaler/Meta-leakage share: Secondary wholesalers accounted for {wholesaler_win_share:.1f}% of lowest-rate occurrences.",
            f"Highest dispersion tier: {most_volatile_tier} exhibited the widest average high-low spread ({most_volatile_pct:.1f}%).",
        ],
        "implications": [
            "Audit static B2B wholesaler allotments via periodic test bookings to pinpoint unauthorized public metasearch leakage.",
            "Deploy Closed User Group (CUG) member rates for T+1 distress inventory rather than discounting public BAR.",
            "Calibrate apparent pre-tax spreads with periodic tax-inclusive domestic vs. inbound spot-checks.",
        ],
        "limitations": [
            "Pre-tax entry-level base rates only: Xotelo/TripAdvisor feeds omit bed types, breakfast, and cancellation attributes.",
            "China mainland hotels typically incur ~16.6% compounded service charge and VAT (10% + 6%); variances under 2%–5% may reflect display basis differences.",
            "Four domestic/luxury benchmarks (Fairmont Beijing, China World Hotel, Legendale, VUE Houhai) lacked mappings in the Xotelo feed and are documented as inbound distribution blind spots.",
        ],
    }

    return {
        "generated_at": datetime.now(_CST).isoformat(timespec="seconds"),
        "kpis": {
            "observations": len(rows),
            "sample_days": len(sample_dates),
            "sample_hotels": len(unique_hotels),
            "mean_disparity_pct": global_stats["mean"],
            "median_disparity_pct": global_stats["median"],
            "q1_pct": global_stats["q1"],
            "q3_pct": global_stats["q3"],
            "iqr_pct": global_stats["iqr"],
            "max_undercut_pct": global_stats["max"],
            "undercut_rate_pct": undercut_rate,
            "wholesaler_win_share_pct": wholesaler_win_share,
            "latest_date": latest_date,
            "latest_sampled_at": latest_sampled_at,
        },
        "channel_win_rates": channel_win_rates,
        "daily_trend": daily_trend,
        "tiers_present": tiers_present,
        "lead_time_comparison": lead_time_comparison,
        "ranking_source_summary": ranking_source_summary,
        "brand_type_summary": brand_type_summary,
        "top15_undercut": top15_undercut,
        "tier_summary": tier_summary,
        "latest_matrix": latest_matrix,
        "domestic_audit": audit_rows,
        "research_brief": research_brief,
    }


if __name__ == "__main__":
    summary = build_summary()
    OUT_JSON.parent.mkdir(parents=True, exist_ok=True)
    OUT_JSON.write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    k = summary["kpis"]
    print(f"已生成 {OUT_JSON}：N={k['observations']}, 天数={k['sample_days']}, 酒店={k['sample_hotels']}, Median={k['median_disparity_pct']}%, IQR={k['iqr_pct']} pp, Max={k['max_undercut_pct']}%")
