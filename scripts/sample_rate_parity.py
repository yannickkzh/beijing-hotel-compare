"""
北京酒店多渠道价格一致性（Rate Parity）低频实证采样脚本（STR 4 层 × 3 家 = 12 家）。

研究设计（Stratified Longitudinal Panel）：
  - Luxury（奢华五星，3 家）：前门文华东方、王府井文华东方、王府半岛酒店
  - Upscale（高端国际连锁，3 家）：新国贸饭店、通州北投希尔顿、东方君悦大酒店
  - Midscale（中端标杆连锁，3 家）：三里屯亚朵酒店、首都机场全季酒店、东直门智选假日酒店
  - Boutique（独立精品，3 家）：后海花间堂、北京怡亨酒店、The Orchid Hotel
  - 预订提前期（Lead Time）：T+1（即时/商旅）、T+7（计划性预订）

输出：
  追加写入 data/beijing_rate_parity_samples.csv，保留全部历史 6 家纵向数据不断裂，
  并向后兼容新增 segment_str、day_of_week、channel_category 字段。
"""
import csv
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Dict, List
import httpx

ROOT_DIR = Path(__file__).resolve().parent.parent
OUT_CSV = ROOT_DIR / "data" / "beijing_rate_parity_samples.csv"
XOTELO_RATES_URL = "https://data.xotelo.com/api/rates"
_CST = timezone(timedelta(hours=8))

SAMPLE_HOTELS: List[Dict[str, str]] = [
    # Luxury (3)
    {"tier": "Luxury", "segment_str": "Luxury", "zh": "北京前门文华东方酒店", "en": "Mandarin Oriental Qianmen, Beijing", "key": "g294212-d28161675"},
    {"tier": "Luxury", "segment_str": "Luxury", "zh": "北京王府井文华东方酒店", "en": "Mandarin Oriental Wangfujing, Beijing", "key": "g294212-d15220823"},
    {"tier": "Luxury", "segment_str": "Luxury", "zh": "北京王府半岛酒店", "en": "The Peninsula Beijing", "key": "g294212-d302020"},
    # Upper Upscale / Upscale (3)
    {"tier": "Upscale", "segment_str": "Upper Upscale", "zh": "北京新国贸饭店", "en": "JEN Beijing by Shangri-La", "key": "g294212-d12128719"},
    {"tier": "Upscale", "segment_str": "Upscale", "zh": "北京通州北投希尔顿酒店", "en": "Hilton Beijing Tongzhou", "key": "g294212-d21149413"},
    {"tier": "Upscale", "segment_str": "Upper Upscale", "zh": "北京东方君悦大酒店", "en": "Grand Hyatt Beijing", "key": "g294212-d305304"},
    # Midscale / Domestic & Intl Select-Service Chains (3)
    {"tier": "Midscale", "segment_str": "Upper Midscale", "zh": "北京三里屯工体北路亚朵酒店", "en": "Atour Hotel Beijing Sanlitun Gongti North Road", "key": "g294212-d33705606"},
    {"tier": "Midscale", "segment_str": "Midscale", "zh": "全季酒店(北京首都机场新国展店)", "en": "JI Hotel Beijing Capital Airport", "key": "g294212-d12279388"},
    {"tier": "Midscale", "segment_str": "Upper Midscale", "zh": "北京东直门智选假日酒店", "en": "Holiday Inn Express Beijing Dongzhimen by IHG", "key": "g294212-d1985101"},
    # Boutique / Independent (3)
    {"tier": "Boutique", "segment_str": "Independent Boutique", "zh": "北京后海花间堂", "en": "Blossom House Beijing Houhai", "key": "g294212-d651034"},
    {"tier": "Boutique", "segment_str": "Independent Boutique", "zh": "北京怡亨酒店", "en": "Hotel Éclat Beijing", "key": "g294212-d3256870"},
    {"tier": "Boutique", "segment_str": "Independent Boutique", "zh": "The Orchid Hotel", "en": "The Orchid Hotel", "key": "g294212-d1857861"},
]

LEAD_DAYS_LIST = [1, 7]

CSV_FIELDS = [
    "sampled_at",
    "tier",
    "hotel_zh",
    "hotel_en",
    "hotel_key",
    "lead_days",
    "checkin",
    "checkout",
    "vendor_code",
    "vendor_name",
    "rate_cny",
    "tax_cny",
    "total_cny",
    "has_tax",
    "segment_str",
    "day_of_week",
    "channel_category",
]


def classify_channel(vendor_name: str, vendor_code: str = "") -> str:
    text = f"{vendor_name} {vendor_code}".lower()
    if any(k in text for k in ("official", "hoteljen", "mandarinoriental", "peninsula", "hyatt", "hilton", "ihg", "shangri-la")):
        return "Official / Direct"
    if any(k in text for k in ("booking", "trip.com", "ctrip", "agoda", "expedia", "hotels.com")):
        return "Major OTA"
    return "Wholesaler / Meta"


def _day_type(iso_date: str) -> str:
    dt = datetime.strptime(iso_date, "%Y-%m-%d")
    # 周五、周六入住通常视为酒店业周末需求（Weekend）
    return "Weekend" if dt.weekday() in (4, 5) else "Weekday"


def run_sampling() -> None:
    OUT_CSV.parent.mkdir(parents=True, exist_ok=True)
    existing_header = None
    if OUT_CSV.exists() and OUT_CSV.stat().st_size > 0:
        with OUT_CSV.open("r", encoding="utf-8-sig", newline="") as rf:
            reader = csv.reader(rf)
            existing_header = next(reader, None)

    # 若旧 CSV 只有 14 列，则无损升级表头以保留全部历史记录
    if existing_header and existing_header != CSV_FIELDS:
        with OUT_CSV.open("r", encoding="utf-8-sig", newline="") as rf:
            old_rows = list(csv.DictReader(rf))
        with OUT_CSV.open("w", encoding="utf-8-sig", newline="") as wf:
            writer = csv.DictWriter(wf, fieldnames=CSV_FIELDS)
            writer.writeheader()
            for r in old_rows:
                tier_val = r.get("tier", "")
                r.setdefault("segment_str", tier_val)
                r.setdefault("day_of_week", _day_type(r["checkin"]) if r.get("checkin") else "")
                r.setdefault("channel_category", classify_channel(r.get("vendor_name", ""), r.get("vendor_code", "")))
                writer.writerow({k: r.get(k, "") for k in CSV_FIELDS})
        existing_header = CSV_FIELDS

    now = datetime.now(_CST)
    sampled_at = now.isoformat(timespec="seconds")
    today = now.date()

    rows_written = 0
    print(f"=== 开始 STR 12 家分层样本低频采样（{sampled_at}）===\n")

    with httpx.Client(timeout=15.0) as client, OUT_CSV.open("a", newline="", encoding="utf-8-sig") as f:
        writer = csv.DictWriter(f, fieldnames=CSV_FIELDS)
        if not existing_header:
            writer.writeheader()

        for lead in LEAD_DAYS_LIST:
            checkin = (today + timedelta(days=lead)).isoformat()
            checkout = (today + timedelta(days=lead + 1)).isoformat()
            dow = _day_type(checkin)
            print(f"--- Lead Time: T+{lead}（入住 {checkin} · {dow}）---")

            for h in SAMPLE_HOTELS:
                rates = []
                for attempt in range(2):
                    try:
                        resp = client.get(
                            XOTELO_RATES_URL,
                            params={
                                "hotel_key": h["key"],
                                "chk_in": checkin,
                                "chk_out": checkout,
                                "currency": "CNY",
                                "rooms": 1,
                                "adults": 2,
                            },
                        )
                        if resp.status_code == 200:
                            rates = ((resp.json().get("result") or {}).get("rates")) or []
                            break
                    except Exception as exc:
                        if attempt == 1:
                            print(f"  [{h['tier']}] {h['zh']} 请求异常: {exc}")
                        time.sleep(1.5)

                valid_prices = []
                for item in rates:
                    r_val = item.get("rate")
                    if not isinstance(r_val, (int, float)) or r_val <= 0:
                        continue
                    t_val = item.get("tax")
                    has_tax = isinstance(t_val, (int, float)) and t_val > 0
                    total = round(float(r_val) + (float(t_val) if has_tax else 0.0), 2)
                    v_code = str(item.get("code") or "")
                    v_name = str(item.get("name") or v_code)
                    cat = classify_channel(v_name, v_code)

                    writer.writerow(
                        {
                            "sampled_at": sampled_at,
                            "tier": h["tier"],
                            "hotel_zh": h["zh"],
                            "hotel_en": h["en"],
                            "hotel_key": h["key"],
                            "lead_days": lead,
                            "checkin": checkin,
                            "checkout": checkout,
                            "vendor_code": v_code,
                            "vendor_name": v_name,
                            "rate_cny": round(float(r_val), 2),
                            "tax_cny": round(float(t_val), 2) if has_tax else "",
                            "total_cny": total,
                            "has_tax": "yes" if has_tax else "no",
                            "segment_str": h["segment_str"],
                            "day_of_week": dow,
                            "channel_category": cat,
                        }
                    )
                    rows_written += 1
                    valid_prices.append((v_name, total))

                if len(valid_prices) >= 2:
                    valid_prices.sort(key=lambda x: x[1])
                    low_v, low_p = valid_prices[0]
                    high_v, high_p = valid_prices[-1]
                    disp_pct = round((high_p - low_p) / high_p * 100.0, 1) if high_p > 0 else 0.0
                    print(
                        f"  [{h['tier']}] {h['zh']} | 渠道={len(valid_prices)} | "
                        f"最低 {low_v} ¥{low_p:.0f} | 最高 {high_v} ¥{high_p:.0f} | Spread={disp_pct:.1f}%"
                    )
                elif len(valid_prices) == 1:
                    print(f"  [{h['tier']}] {h['zh']} | 仅 1 渠道: {valid_prices[0][0]} ¥{valid_prices[0][1]:.0f}")
                else:
                    print(f"  [{h['tier']}] {h['zh']} | 暂无报价返回")

                time.sleep(1.8)
            print()

    print(f"采样完成！本次追加写入 {rows_written} 条记录 -> {OUT_CSV}")


if __name__ == "__main__":
    run_sampling()
