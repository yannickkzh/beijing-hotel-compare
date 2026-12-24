"""
北京酒店多渠道价格一致性（Rate Parity）低频实证采样脚本。

研究设计（Stratified Sampling 分层抽样）：
  - Luxury（奢华五星）：北京前门文华东方酒店、北京王府井文华东方酒店
  - Upscale（高端国际联号）：北京新国贸饭店、北京通州北投希尔顿酒店
  - Boutique（精品/生活方式）：北京后海花间堂、北京怡亨酒店
  - 预订提前期（Lead Time）：T+1（即时/商旅）、T+7（计划性预订）

输出：
  追加写入 data/beijing_rate_parity_samples.csv，方便连续 7-14 天积累面板数据（Panel Data）
  用于计算渠道破价频率（Undercutting Rate）、离散度（Disparity %）及提前期价差。
"""
import csv
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import List, Dict
import httpx

ROOT_DIR = Path(__file__).resolve().parent.parent
OUT_CSV = ROOT_DIR / "data" / "beijing_rate_parity_samples.csv"
XOTELO_RATES_URL = "https://data.xotelo.com/api/rates"
_CST = timezone(timedelta(hours=8))

SAMPLE_HOTELS: List[Dict[str, str]] = [
    {"tier": "Luxury", "zh": "北京前门文华东方酒店", "en": "Mandarin Oriental Qianmen, Beijing", "key": "g294212-d28161675"},
    {"tier": "Luxury", "zh": "北京王府井文华东方酒店", "en": "Mandarin Oriental Wangfujing, Beijing", "key": "g294212-d15220823"},
    {"tier": "Upscale", "zh": "北京新国贸饭店", "en": "JEN Beijing by Shangri-La", "key": "g294212-d12128719"},
    {"tier": "Upscale", "zh": "北京通州北投希尔顿酒店", "en": "Hilton Beijing Tongzhou", "key": "g294212-d21149413"},
    {"tier": "Boutique", "zh": "北京后海花间堂", "en": "Blossom House Beijing Houhai", "key": "g294212-d651034"},
    {"tier": "Boutique", "zh": "北京怡亨酒店", "en": "Hotel Éclat Beijing", "key": "g294212-d3256870"},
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
]


def run_sampling() -> None:
    OUT_CSV.parent.mkdir(parents=True, exist_ok=True)
    file_exists = OUT_CSV.exists() and OUT_CSV.stat().st_size > 0
    now = datetime.now(_CST)
    sampled_at = now.isoformat(timespec="seconds")
    today = now.date()

    rows_written = 0
    print(f"=== 开始低频采样（{sampled_at}）===\n")

    with httpx.Client(timeout=15.0) as client, OUT_CSV.open("a", newline="", encoding="utf-8-sig") as f:
        writer = csv.DictWriter(f, fieldnames=CSV_FIELDS)
        if not file_exists:
            writer.writeheader()

        for lead in LEAD_DAYS_LIST:
            checkin = (today + timedelta(days=lead)).isoformat()
            checkout = (today + timedelta(days=lead + 1)).isoformat()
            print(f"--- Lead Time: T+{lead}（入住 {checkin}）---")

            for h in SAMPLE_HOTELS:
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
                    data = resp.json() if resp.status_code == 200 else {}
                    rates = ((data.get("result") or {}).get("rates")) or []
                except Exception as exc:
                    print(f"  [{h['tier']}] {h['zh']} 请求异常: {exc}")
                    time.sleep(1.5)
                    continue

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
                        f"  [{h['tier']}] {h['zh']} | 渠道数={len(valid_prices)} | "
                        f"最低 {low_v} ¥{low_p:.0f} | 最高 {high_v} ¥{high_p:.0f} | Disparity={disp_pct:.1f}%"
                    )
                elif len(valid_prices) == 1:
                    print(f"  [{h['tier']}] {h['zh']} | 仅 1 渠道报价: {valid_prices[0][0]} ¥{valid_prices[0][1]:.0f}")
                else:
                    print(f"  [{h['tier']}] {h['zh']} | 暂无报价返回")

                time.sleep(1.5)  # 低频礼貌采样间隔
            print()

    print(f"采样完成！本次追加写入 {rows_written} 条记录 -> {OUT_CSV}")


if __name__ == "__main__":
    run_sampling()
