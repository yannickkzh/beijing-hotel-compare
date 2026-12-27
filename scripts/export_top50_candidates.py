"""
从本地 SQLite（2,784 家已绑定有效 Xotelo/TripAdvisor hotel_key 的北京酒店）中，
导出 Top 80 候选池 data/top50_candidates_review.csv 供人工对照携程口碑榜与猫途鹰前 50 审核。
"""
import csv
import sqlite3
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DB_PATH = ROOT / "beijing_hotels.db"
CSV_PATH = ROOT / "data" / "beijing_rate_parity_samples.csv"
OUT_PATH = ROOT / "data" / "top50_candidates_review.csv"

CURRENT_12 = {
    "g294212-d28161675", "g294212-d15220823", "g294212-d302020",
    "g294212-d12128719", "g294212-d21149413", "g294212-d305304",
    "g294212-d33705606", "g294212-d12279388", "g294212-d1985101",
    "g294212-d651034", "g294212-d3256870", "g294212-d1857861",
}


def has_zh(s: str) -> bool:
    return any("\u4e00" <= ch <= "\u9fff" for ch in (s or ""))


def guess_seg(name_zh: str, name_en: str) -> str:
    t = f"{name_zh} {name_en}".lower()
    if any(k in t for k in (
        "mandarin oriental", "peninsula", "rosewood", "bvlgari", "waldorf",
        "ritz-carlton", "ritz carlton", "st. regis", "park hyatt", "four seasons",
        "aman", "puxuan", "文华东方", "半岛", "瑰丽", "宝格丽", "华尔道夫",
        "丽思卡尔顿", "瑞吉", "柏悦", "四季", "璞瑄",
    )):
        return "Luxury"
    if any(k in t for k in (
        "grand hyatt", "shangri-la", "kerry", "jen ", "hilton", "marriott",
        "jw marriott", "intercontinental", "conrad", "sofitel", "westin",
        "sheraton", "kempinski", "pullman", "pan pacific", "nuo hotel",
        "君悦", "香格里拉", "嘉里", "新国贸", "希尔顿", "万豪", "洲际",
        "康莱德", "索菲特", "威斯汀", "喜来登", "凯宾斯基", "铂尔曼", "泛太平洋", "诺金", "天伦王朝",
    )):
        return "Upper Upscale/Upscale"
    if any(k in t for k in (
        "atour", "ji hotel", "holiday inn", "novotel", "mercure", "courtyard",
        "fairfield", "citigo", "亚朵", "全季", "智选假日", "假日酒店", "诺富特", "美居", "万怡", "万枫",
    )):
        return "Midscale"
    if any(k in t for k in (
        "blossom house", "éclat", "eclat", "orchid", "boutique", "hutong",
        "courtyard house", "花间堂", "怡亨", "兰亭", "精品", "四合院",
    )):
        return "Boutique"
    return "Upscale/Other"


def main() -> None:
    existing_keys = set(CURRENT_12)
    if CSV_PATH.exists():
        with CSV_PATH.open("r", encoding="utf-8-sig", newline="") as f:
            for r in csv.DictReader(f):
                k = (r.get("hotel_key") or "").strip()
                if k:
                    existing_keys.add(k)

    conn = sqlite3.connect(str(DB_PATH))
    rows = conn.execute(
        "SELECT ctrip_id, name, COALESCE(name_en, ''), star_rating, district FROM hotels WHERE ctrip_id LIKE 'g%' ORDER BY star_rating DESC, id ASC"
    ).fetchall()
    conn.close()

    seg_rank = {"Luxury": 0, "Upper Upscale/Upscale": 1, "Boutique": 2, "Midscale": 3, "Upscale/Other": 4}
    candidates = []
    seen = set()
    for key, zh, en, rating, dist in rows:
        if not key or key in seen:
            continue
        seen.add(key)
        in_csv = key in existing_keys
        en_clean = (en or zh or "").strip()
        verified_zh = has_zh(zh) and zh != en_clean
        seg = guess_seg(zh, en_clean)
        score_tuple = (
            0 if in_csv else 1,
            0 if verified_zh else 1,
            seg_rank.get(seg, 4),
            -float(rating or 0),
            en_clean.lower(),
        )
        candidates.append((score_tuple, {
            "hotel_key": key,
            "name_zh": zh if verified_zh else "",
            "name_en": en_clean,
            "rating": round(float(rating or 0), 1),
            "review_count": "",
            "segment_str": seg,
            "district": dist,
            "in_existing_csv": "yes" if in_csv else "no",
        }))

    candidates.sort(key=lambda x: x[0])
    top80 = [x[1] for x in candidates[:80]]

    fields = ["hotel_key", "name_zh", "name_en", "rating", "review_count", "segment_str", "district", "in_existing_csv"]
    with OUT_PATH.open("w", encoding="utf-8-sig", newline="") as f:
        w = csv.DictWriter(f, fieldnames=fields)
        w.writeheader()
        w.writerows(top80)

    print(f"Exported {len(top80)} candidates to {OUT_PATH}\n")
    for i, r in enumerate(top80[:50], 1):
        print(f"{i:>2}. {r['hotel_key']} | {r['name_zh'] or '-'} | {r['name_en']} | {r['rating']} | {r['segment_str']} | in_csv={r['in_existing_csv']}")


if __name__ == "__main__":
    main()
