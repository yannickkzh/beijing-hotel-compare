"""
北京 Top 50 标杆酒店（携程口碑榜 + TripAdvisor 猫途鹰双榜队列）多渠道价格一致性低频采样脚本。

特点：
  - 外部配置驱动：直接读取 data/top50_cohort.csv，不再硬编码酒店列表。
  - 防限流加固：50 家 × 2 提前期（T+1 / T+7）= 100 次轻量请求，
    每次随机休眠 2.2–3.8 秒，单店异常捕获 + 最多 2 次指数退避重试，429/超时自动降速。
  - 向后兼容：保留历史旧记录（自动补齐缺失新列），追加 ranking_source 与 brand_type。
"""
import csv
import random
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Dict, List
import httpx

ROOT_DIR = Path(__file__).resolve().parent.parent
COHORT_CSV = ROOT_DIR / "data" / "top50_cohort.csv"
OUT_CSV = ROOT_DIR / "data" / "beijing_rate_parity_samples.csv"
XOTELO_RATES_URL = "https://data.xotelo.com/api/rates"
_CST = timezone(timedelta(hours=8))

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
    "ranking_source",
    "brand_type",
]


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
    """严格基于精确白名单集合分类渠道，杜绝子串误匹配。"""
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
        print(f"    [WARN] Unknown vendor -> vendor_name={vendor_name!r}, vendor_code={vendor_code!r} (classified as 'Other / Meta')")
    return "Other / Meta"


def _day_type(iso_date: str) -> str:
    dt = datetime.strptime(iso_date, "%Y-%m-%d")
    return "Weekend" if dt.weekday() in (4, 5) else "Weekday"


def load_cohort() -> List[Dict[str, str]]:
    if not COHORT_CSV.exists():
        raise FileNotFoundError(f"未找到队列配置文件：{COHORT_CSV}")
    with COHORT_CSV.open("r", encoding="utf-8-sig", newline="") as f:
        return [r for r in csv.DictReader(f) if (r.get("hotel_key") or "").strip()]


def _ensure_csv_schema(cohort_map: Dict[str, Dict[str, str]]) -> bool:
    """无损升级历史 CSV 表头至最新 CSV_FIELDS，绝不丢失旧记录。返回文件是否已存在。"""
    if not OUT_CSV.exists() or OUT_CSV.stat().st_size == 0:
        return False

    with OUT_CSV.open("r", encoding="utf-8-sig", newline="") as rf:
        reader = csv.reader(rf)
        existing_header = next(reader, None)

    if existing_header == CSV_FIELDS:
        return True

    with OUT_CSV.open("r", encoding="utf-8-sig", newline="") as rf:
        old_rows = list(csv.DictReader(rf))

    with OUT_CSV.open("w", encoding="utf-8-sig", newline="") as wf:
        writer = csv.DictWriter(wf, fieldnames=CSV_FIELDS)
        writer.writeheader()
        for r in old_rows:
            hk = (r.get("hotel_key") or "").strip()
            meta = cohort_map.get(hk, {})
            r.setdefault("segment_str", meta.get("segment_str") or r.get("tier", ""))
            r.setdefault("day_of_week", _day_type(r["checkin"]) if r.get("checkin") else "")
            r.setdefault("channel_category", classify_channel(r.get("vendor_name", ""), r.get("vendor_code", "")))
            r.setdefault("ranking_source", meta.get("ranking_source", ""))
            r.setdefault("brand_type", meta.get("brand_type", ""))
            writer.writerow({k: r.get(k, "") for k in CSV_FIELDS})
    return True


def _fetch_with_backoff(client: httpx.Client, hotel_key: str, checkin: str, checkout: str, max_retries: int = 2) -> tuple[list, bool]:
    """带指数退避与 429 自动降速的轻量查询，返回 (rates, ok)。"""
    for attempt in range(max_retries + 1):
        try:
            resp = client.get(
                XOTELO_RATES_URL,
                params={
                    "hotel_key": hotel_key,
                    "chk_in": checkin,
                    "chk_out": checkout,
                    "currency": "CNY",
                    "rooms": 1,
                    "adults": 2,
                },
            )
            if resp.status_code == 200:
                rates = ((resp.json().get("result") or {}).get("rates")) or []
                return rates, True
            if resp.status_code == 429:
                wait_s = 6.0 * (2 ** attempt)
                print(f"    [429 限流] 自动降速等待 {wait_s:.1f}s 后重试...")
                time.sleep(wait_s)
                continue
            if resp.status_code >= 500:
                time.sleep(2.5 * (2 ** attempt))
                continue
            return [], False
        except Exception as exc:
            if attempt < max_retries:
                time.sleep(2.5 * (2 ** attempt))
            else:
                print(f"    [重试耗尽] {hotel_key}: {type(exc).__name__}")
                return [], False
    return [], False


def run_sampling() -> None:
    OUT_CSV.parent.mkdir(parents=True, exist_ok=True)
    cohort = load_cohort()
    cohort_map = {r["hotel_key"].strip(): r for r in cohort}
    has_file = _ensure_csv_schema(cohort_map)

    now = datetime.now(_CST)
    sampled_at = now.isoformat(timespec="seconds")
    today = now.date()

    total_tasks = len(cohort) * len(LEAD_DAYS_LIST)
    succeeded_tasks = 0
    failed_tasks = 0
    rows_written = 0

    print(f"=== 开始北京 Top {len(cohort)} 双榜黄金队列采样（{sampled_at} · 共 {total_tasks} 次请求）===\n")

    with httpx.Client(timeout=15.0) as client, OUT_CSV.open("a", newline="", encoding="utf-8-sig") as f:
        writer = csv.DictWriter(f, fieldnames=CSV_FIELDS)
        if not has_file:
            writer.writeheader()

        for lead in LEAD_DAYS_LIST:
            checkin = (today + timedelta(days=lead)).isoformat()
            checkout = (today + timedelta(days=lead + 1)).isoformat()
            dow = _day_type(checkin)
            print(f"--- Lead Time: T+{lead}（入住 {checkin} · {dow}）---")

            for h in cohort:
                hk = h["hotel_key"].strip()
                zh = h.get("name_zh", "").strip()
                en = h.get("name_en", "").strip()
                seg = h.get("segment_str", "").strip() or "Upscale"
                ranking_src = h.get("ranking_source", "").strip()
                brand_type = h.get("brand_type", "").strip()

                rates, ok = _fetch_with_backoff(client, hk, checkin, checkout, max_retries=2)
                if ok:
                    succeeded_tasks += 1
                else:
                    failed_tasks += 1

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
                            "tier": seg,
                            "hotel_zh": zh,
                            "hotel_en": en,
                            "hotel_key": hk,
                            "lead_days": lead,
                            "checkin": checkin,
                            "checkout": checkout,
                            "vendor_code": v_code,
                            "vendor_name": v_name,
                            "rate_cny": round(float(r_val), 2),
                            "tax_cny": round(float(t_val), 2) if has_tax else "",
                            "total_cny": total,
                            "has_tax": "yes" if has_tax else "no",
                            "segment_str": seg,
                            "day_of_week": dow,
                            "channel_category": cat,
                            "ranking_source": ranking_src,
                            "brand_type": brand_type,
                        }
                    )
                    rows_written += 1
                    valid_prices.append((v_name, total))

                if len(valid_prices) >= 2:
                    valid_prices.sort(key=lambda x: x[1])
                    low_v, low_p = valid_prices[0]
                    high_v, high_p = valid_prices[-1]
                    spread = round((high_p - low_p) / high_p * 100.0, 1) if high_p > 0 else 0.0
                    print(f"  [{h.get('cohort_rank')}] {zh} | n={len(valid_prices)} | 低 {low_v} ¥{low_p:.0f} | Spread={spread:.1f}%")
                elif len(valid_prices) == 1:
                    print(f"  [{h.get('cohort_rank')}] {zh} | 仅1渠道 {valid_prices[0][0]} ¥{valid_prices[0][1]:.0f}")
                else:
                    print(f"  [{h.get('cohort_rank')}] {zh} | 暂无报价或跳过")

                f.flush()
                time.sleep(random.uniform(2.2, 3.8))
            print()

    print(f"=== 采样完成汇总：{succeeded_tasks}/{total_tasks} succeeded, {failed_tasks} failed/skipped, 新增 {rows_written} 条渠道报价 -> {OUT_CSV} ===")


if __name__ == "__main__":
    run_sampling()
