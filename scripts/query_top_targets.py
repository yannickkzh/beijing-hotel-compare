"""
全库（2,784 家带有效 Xotelo/TripAdvisor hotel_key 的北京酒店）精准补捞脚本。
忽略 name_zh 是否为空，按英文/中文关键词匹配北京双榜顶流酒店，并核验 Pan Pacific 重复 key。
"""
import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path
import httpx

ROOT = Path(__file__).resolve().parent.parent
DB_PATH = ROOT / "beijing_hotels.db"
_CST = timezone(timedelta(hours=8))

TARGETS = [
    ("1. Bvlgari / Bulgari (宝格丽)", ["bvlgari", "bulgari", "宝格丽"]),
    ("2. Aman / Summer Palace (颐和安缦)", ["aman", "summer palace", "颐和安缦"]),
    ("3. Xitan (悉昙)", ["xitan", "悉昙"]),
    ("4. China World Summit Wing (国贸大酒店)", ["summit wing", "国贸大酒店"]),
    ("5. Ritz-Carlton Financial Street (金融街丽思卡尔顿)", ["ritz-carlton", "ritz carlton", "financial street"]),
    ("6. Regent Beijing (北京丽晶)", ["regent beijing", "the regent", "丽晶"]),
    ("7. Fairmont Beijing (华彬费尔蒙)", ["fairmont", "费尔蒙"]),
    ("8. Beijing Hotel NUO (王府井诺金饭店)", ["beijing hotel nuo", "nuo", "诺金"]),
    ("9. Renaissance Beijing Wangfujing (王府井金茂万丽)", ["renaissance", "万丽"]),
    ("10. Kerry Hotel (嘉里大酒店)", ["kerry", "嘉里"]),
    ("11. China World Hotel (中国大饭店)", ["china world hotel", "中国大饭店"]),
    ("12. Hilton Beijing Wangfujing (王府井希尔顿)", ["hilton beijing wangfujing", "王府井希尔顿"]),
    ("13. Legendale (励骏酒店)", ["legendale", "励骏"]),
    ("14. Grand Hotel Beijing (贵宾楼饭店)", ["grand hotel beijing", "贵宾楼"]),
    ("15. EAST Beijing (东隅酒店)", ["east beijing", "east, beijing", "东隅"]),
    ("16. Hyatt Regency Beijing Wangjing (望京凯悦)", ["wangjing", "望京凯悦"]),
    ("17. Westin Beijing (威斯汀)", ["westin", "威斯汀"]),
    ("18. Kempinski (燕莎/日出东方凯宾斯基)", ["kempinski", "凯宾斯基"]),
    ("19. Shangri-La Shougang (首钢园香格里拉)", ["shougang", "首钢园"]),
    ("20. CHAO Sanlitun (三里屯CHAO)", ["chao sanlitun", "chao hotel", "chao"]),
    ("21. Yanqi Hotel (雁栖酒店)", ["yanqi", "雁栖"]),
    ("22. VUE Hotel (后海VUE)", ["vue hotel", "vue houhai"]),
    ("23. Park Plaza Beijing Wangfujing (王府井丽亭)", ["park plaza", "丽亭"]),
    ("24. Prime Hotel (华侨大厦睿世)", ["prime hotel", "华侨大厦"]),
    ("25. Universal Studios / NUO Resort (环球影城/诺金度假)", ["universal studios", "nuo resort", "环球影城"]),
    ("26. Temple / Cote Cour / Peking Yard / Grand Millennium", ["temple hotel", "cote cour", "peking yard", "grand millennium", "千禧", "东景缘"]),
]


def main() -> None:
    conn = sqlite3.connect(str(DB_PATH))
    rows = conn.execute(
        "SELECT ctrip_id, name, COALESCE(name_en, ''), star_rating FROM hotels WHERE ctrip_id LIKE 'g%' ORDER BY star_rating DESC"
    ).fetchall()
    conn.close()

    unmatched = []
    print(f"=== 全库 {len(rows)} 家带 hotel_key 酒店精准补捞结果 ===\n")
    for label, kws in TARGETS:
        hits = []
        seen = set()
        for key, zh, en, rating in rows:
            if key in seen:
                continue
            blob = f"{zh} {en}".lower()
            # 对 ritz-carlton financial street 和 chao 做更精确匹配避免噪音
            if "financial street" in kws:
                ok = ("ritz" in blob or "丽思" in blob) and ("financial" in blob or "金融街" in blob)
            elif "chao" in kws:
                ok = ("chao" in blob and ("sanlitun" in blob or "hotel" in blob or "三里屯" in blob))
            else:
                ok = any(kw in blob for kw in kws)
            if ok:
                seen.add(key)
                hits.append((key, zh, en, rating))
        if hits:
            print(f"[命中] {label}")
            for key, zh, en, rating in hits[:5]:
                print(f"   - {key} | zh={zh} | en={en} | ★{rating}")
        else:
            print(f"[未命中] {label}")
            unmatched.append(label)

    print("\n=== 未命中名单 ===")
    for u in unmatched:
        print(" -", u)

    print("\n=== 核验 Pan Pacific Beijing 重复 key ===")
    ci = (datetime.now(_CST).date() + timedelta(days=7)).isoformat()
    co = (datetime.now(_CST).date() + timedelta(days=8)).isoformat()
    with httpx.Client(timeout=12.0) as client:
        for pk in ("g294212-d12730758", "g294212-d33254136"):
            try:
                r = client.get(
                    "https://data.xotelo.com/api/rates",
                    params={"hotel_key": pk, "chk_in": ci, "chk_out": co, "currency": "CNY", "rooms": 1, "adults": 2},
                )
                rates = ((r.json().get("result") or {}).get("rates")) or []
                print(f"  {pk} ({ci}): 返回 {len(rates)} 个渠道 -> {[(x.get('name'), x.get('rate')) for x in rates[:3]]}")
            except Exception as e:
                print(f"  {pk}: 请求异常 {e}")


if __name__ == "__main__":
    main()
