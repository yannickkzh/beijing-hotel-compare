"""
将 data/beijing_rate_parity_samples.csv 聚合生成轻量级 docs/panel_summary.json，
供 GitHub Pages 静态看板（Tab 1 实证面板 & Tab 3 英文研究简报）直接读取展示。
"""
import csv
import json
import statistics
from collections import Counter, defaultdict
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List
from urllib.parse import quote

ROOT_DIR = Path(__file__).resolve().parent.parent
CSV_PATH = ROOT_DIR / "data" / "beijing_rate_parity_samples.csv"
DEEP_LINKS_PATH = ROOT_DIR / "data" / "sample_deep_links.json"
AUDIT_CSV_PATH = ROOT_DIR / "data" / "domestic_vs_inbound_audit.csv"
OUT_JSON = ROOT_DIR / "docs" / "panel_summary.json"
_CST = timezone(timedelta(hours=8))


def classify_channel(vendor_name: str, vendor_code: str = "") -> str:
    text = f"{vendor_name} {vendor_code}".lower()
    if any(k in text for k in ("official", "hoteljen", "mandarinoriental", "peninsula", "hyatt", "hilton", "ihg", "shangri-la")):
        return "Official / Direct"
    if any(k in text for k in ("booking", "trip.com", "ctrip", "agoda", "expedia", "hotels.com")):
        return "Major OTA"
    return "Wholesaler / Meta"


def _parity_badge(abs_disparity_pct: float) -> str:
    if abs_disparity_pct < 2.0:
        return "in_parity"
    if abs_disparity_pct <= 5.0:
        return "minor_variance"
    return "severe_leakage"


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
    out: List[Dict[str, Any]] = []
    with AUDIT_CSV_PATH.open("r", encoding="utf-8-sig", newline="") as f:
        lines = [line for line in f if line.strip() and not line.lstrip().startswith("#")]
    if len(lines) <= 1:
        return []
    for r in csv.DictReader(lines):
        out.append(dict(r))
    return out


def _build_channel_url(vendor_name: str, hotel_en: str, hotel_key: str, checkin: str, checkout: str, deep_links: Dict[str, Any]) -> tuple[str, bool]:
    dl = deep_links.get(hotel_key, {})
    v_low = vendor_name.lower()
    kw = quote(hotel_en, safe="")
    if "booking" in v_low:
        return (
            dl.get("booking") or f"https://www.booking.com/searchresults.zh-cn.html?ss={kw}&checkin={checkin}&checkout={checkout}&group_adults=2&no_rooms=1&selected_currency=CNY",
            bool(dl.get("booking")),
        )
    if "trip.com" in v_low or "ctrip" in v_low:
        return (
            dl.get("trip_com") or f"https://www.trip.com/hotels/list?city=1&cityName=Beijing&checkin={checkin}&checkout={checkout}&keyword={kw}&curr=CNY",
            bool(dl.get("trip_com")),
        )
    if "agoda" in v_low:
        return (
            dl.get("agoda") or f"https://www.agoda.com/zh-cn/search?city=16440&checkIn={checkin}&checkOut={checkout}&rooms=1&adults=2&textToSearch={kw}&currencyCode=CNY",
            bool(dl.get("agoda")),
        )
    return (
        dl.get("tripadvisor") or f"https://www.tripadvisor.com/Hotel_Review-{hotel_key}.html",
        True,
    )


def build_summary() -> Dict[str, Any]:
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
                r["_price"] = price
                r["_sample_date"] = sampled_at[:10]
                r["_lead"] = int(r.get("lead_days") or 1)
                r["_cat"] = (r.get("channel_category") or "").strip() or classify_channel(
                    r.get("vendor_name", ""), r.get("vendor_code", "")
                )
                rows.append(r)

    if not rows:
        return {
            "generated_at": datetime.now(_CST).isoformat(timespec="seconds"),
            "kpis": {"observations": 0, "sample_days": 0, "sample_hotels": 0, "mean_disparity_pct": 0.0, "undercut_rate_pct": 0.0, "latest_sampled_at": ""},
            "channel_win_rates": [],
            "daily_trend": [],
            "lead_time_comparison": [],
            "latest_matrix": [],
            "tier_summary": [],
            "domestic_audit": audit_rows,
            "research_brief": {},
        }

    # 分组键：(sample_date, hotel_key, lead_days)
    groups: Dict[tuple, List[Dict[str, Any]]] = defaultdict(list)
    for r in rows:
        groups[(r["_sample_date"], r["hotel_key"], r["_lead"])].append(r)

    win_counter: Counter = Counter()
    win_category: Dict[str, str] = {}
    disparities_all: List[float] = []
    undercut_count = 0
    total_group_obs = 0

    daily_by_tier: Dict[str, Dict[str, List[float]]] = defaultdict(lambda: defaultdict(list))
    lead_by_tier: Dict[str, Dict[int, List[float]]] = defaultdict(lambda: defaultdict(list))
    tier_disparities: Dict[str, List[float]] = defaultdict(list)
    sample_dates = sorted({r["_sample_date"] for r in rows})
    latest_date = sample_dates[-1]
    latest_sampled_at = max(r["sampled_at"] for r in rows)

    group_records = []
    for (s_date, h_key, lead), g_rows in groups.items():
        # 按渠道去重取最低价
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
        # 计算基准价：优先 Major OTA 中位数，否则使用 Booking/Trip.com 或整体最高价
        major_prices = [o["_price"] for o in offers if o["_cat"] == "Major OTA"]
        benchmark = statistics.median(major_prices) if major_prices else statistics.median(o["_price"] for o in offers)
        if benchmark <= 0:
            continue

        # 最低价相对基准价的偏离幅度（正值代表破价幅度%）
        undercut_pct = round(max(0.0, (benchmark - lowest["_price"]) / benchmark * 100.0), 2)
        spread_pct = round((highest["_price"] - lowest["_price"]) / highest["_price"] * 100.0, 2)

        win_counter[lowest["vendor_name"]] += 1
        win_category[lowest["vendor_name"]] = lowest["_cat"]
        disparities_all.append(undercut_pct)
        total_group_obs += 1
        if undercut_pct > 5.0:
            undercut_count += 1

        tier = lowest["tier"]
        daily_by_tier[s_date][tier].append(spread_pct)
        lead_by_tier[tier][lead].append(spread_pct)
        tier_disparities[tier].append(spread_pct)

        group_records.append((s_date, h_key, lead, offers, lowest, highest, benchmark, undercut_pct, spread_pct))

    # 渠道最低价胜率
    total_wins = sum(win_counter.values()) or 1
    channel_win_rates = [
        {
            "channel": ch,
            "category": win_category[ch],
            "wins": cnt,
            "win_rate_pct": round(cnt / total_wins * 100.0, 1),
        }
        for ch, cnt in win_counter.most_common()
    ]

    # 日度趋势（兼容单日与多日）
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

    # 提前期对比（T+1 vs T+7）
    lead_time_comparison = []
    for t in tiers_present:
        t1_vals = lead_by_tier[t].get(1, [])
        t7_vals = lead_by_tier[t].get(7, [])
        lead_time_comparison.append(
            {
                "tier": t,
                "t1_avg_spread_pct": round(statistics.mean(t1_vals), 1) if t1_vals else 0.0,
                "t7_avg_spread_pct": round(statistics.mean(t7_vals), 1) if t7_vals else 0.0,
            }
        )

    # 档次汇总
    tier_summary = [
        {
            "tier": t,
            "avg_spread_pct": round(statistics.mean(vals), 1),
            "sample_count": len(vals),
        }
        for t, vals in sorted(tier_disparities.items(), key=lambda x: -statistics.mean(x[1]))
        if vals
    ]

    # 最新一日真实跨渠道报价矩阵
    latest_matrix = []
    for (s_date, h_key, lead, offers, lowest, highest, benchmark, undercut_pct, spread_pct) in group_records:
        if s_date != latest_date:
            continue
        formatted_offers = []
        for o in offers:
            url, is_exact = _build_channel_url(o["vendor_name"], o["hotel_en"], h_key, o["checkin"], o["checkout"], deep_links)
            delta_pct = round((o["_price"] - benchmark) / benchmark * 100.0, 1)
            formatted_offers.append(
                {
                    "vendor": o["vendor_name"],
                    "category": o["_cat"],
                    "price": round(o["_price"], 0),
                    "has_tax": o.get("has_tax") == "yes",
                    "delta_vs_benchmark_pct": delta_pct,
                    "url": url,
                    "is_exact": is_exact,
                }
            )
        latest_matrix.append(
            {
                "hotel_zh": lowest["hotel_zh"],
                "hotel_en": lowest["hotel_en"],
                "hotel_key": h_key,
                "tier": lowest["tier"],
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
            }
        )
    latest_matrix.sort(key=lambda x: (x["lead_days"], -x["undercut_pct"]))

    # 全局 KPI
    mean_disp = round(statistics.mean(disparities_all), 1) if disparities_all else 0.0
    undercut_rate = round(undercut_count / total_group_obs * 100.0, 1) if total_group_obs else 0.0
    wholesaler_wins = sum(c["wins"] for c in channel_win_rates if c["category"] == "Wholesaler / Meta")
    wholesaler_win_share = round(wholesaler_wins / total_wins * 100.0, 1)

    unique_hotels = sorted({r["hotel_key"] for r in rows})
    top_channel = channel_win_rates[0]["channel"] if channel_win_rates else "N/A"
    top_channel_pct = channel_win_rates[0]["win_rate_pct"] if channel_win_rates else 0.0
    most_volatile_tier = tier_summary[0]["tier"] if tier_summary else "N/A"
    most_volatile_pct = tier_summary[0]["avg_spread_pct"] if tier_summary else 0.0

    research_brief = {
        "title": "Cross-Channel Rate Parity & Wholesaler Leakage in Beijing's International Hotel Market",
        "subtitle": f"Empirical Evidence from an Automated Longitudinal Panel ({sample_dates[0]} to {latest_date})",
        "author": "Yukun Zhang (Yannick) · BSc in Hospitality Management, Beijing Hospitality Institute",
        "abstract": (
            f"This brief examines multi-channel rate parity across {len(unique_hotels)} STR-stratified Beijing hotels "
            f"({len(rows)} channel-rate observations across {len(sample_dates)} sampling day(s), evaluated at T+1 and T+7 lead times). "
            f"Using Major OTA median rates as the parity benchmark, average lowest-rate undercut reaches {mean_disp:.1f}%, "
            f"with {undercut_rate:.1f}% of property-date observations exhibiting severe leakage (>5% below benchmark)."
        ),
        "findings": [
            f"Leading lowest-rate channel: {top_channel} captured {top_channel_pct:.1f}% of all lowest-rate wins across the observed panel.",
            f"Wholesaler/Meta-leakage share: Secondary wholesalers and meta channels accounted for {wholesaler_win_share:.1f}% of lowest-rate occurrences.",
            f"Highest price dispersion segment: {most_volatile_tier} exhibited the widest average high-low spread ({most_volatile_pct:.1f}%).",
            "Lead-time divergence: Comparing T+1 (last-minute) against T+7 (advance purchase) reveals heterogeneous yield protection versus wholesale leakage across hotel tiers.",
        ],
        "implications": [
            "Audit static B2B wholesaler allotments via periodic test bookings to identify unauthorized room-rate leakage onto public metasearch sites.",
            "Deploy Closed User Group (CUG) member rates for T+1 distress inventory rather than lowering public BAR, protecting brand price integrity.",
            "Standardize tax-inclusive display monitoring across inbound international channels to separate apparent tax-basis variance from true rate undercutting.",
        ],
        "limitations": [
            "Pre-tax entry-level base rates only: Xotelo/TripAdvisor feeds do not decompose bed types, breakfast inclusions, or cancellation flexibility.",
            "China mainland hotels typically incur ~16.6% combined service charge and VAT (10% + 6% compounded); variances under 2%–5% may reflect tax-display differences rather than contractual breaches.",
            "Scope focuses on international inbound distribution channels (Booking.com, Trip.com, Agoda, TripAdvisor) due to strict login walls on domestic CN OTAs.",
        ],
    }

    return {
        "generated_at": datetime.now(_CST).isoformat(timespec="seconds"),
        "kpis": {
            "observations": len(rows),
            "sample_days": len(sample_dates),
            "sample_hotels": len(unique_hotels),
            "mean_disparity_pct": mean_disp,
            "undercut_rate_pct": undercut_rate,
            "wholesaler_win_share_pct": wholesaler_win_share,
            "latest_date": latest_date,
            "latest_sampled_at": latest_sampled_at,
        },
        "channel_win_rates": channel_win_rates,
        "daily_trend": daily_trend,
        "tiers_present": tiers_present,
        "lead_time_comparison": lead_time_comparison,
        "tier_summary": tier_summary,
        "latest_matrix": latest_matrix,
        "domestic_audit": audit_rows,
        "research_brief": research_brief,
    }


if __name__ == "__main__":
    summary = build_summary()
    OUT_JSON.parent.mkdir(parents=True, exist_ok=True)
    OUT_JSON.write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"已生成 {OUT_JSON}：观测数={summary['kpis']['observations']}，样本天数={summary['kpis']['sample_days']}，平均破价={summary['kpis']['mean_disparity_pct']}%")
