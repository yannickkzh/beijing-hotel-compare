"""
扩容 Xotelo 北京实时比价酒店库至 1,000 家，并通过本地高德中文库按经纬度（<250m）
自动匹配补齐官方中文名，形成中英文双语酒店名称（name=中文名, name_en=英文名）。
"""
import sys
import time
from pathlib import Path
import httpx

ROOT_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT_DIR))

from app.database import get_connection, init_db
from app.matcher import haversine_distance

XOTELO_LIST_URL = "https://data.xotelo.com/api/list"
BEIJING_LOCATION_KEY = "g294212"

KNOWN_ZH_NAMES = {
    "Mandarin Oriental Qianmen, Beijing": "北京前门文华东方酒店",
    "Mandarin Oriental Wangfujing, Beijing": "北京王府井文华东方酒店",
    "JEN Beijing by Shangri-La": "北京新国贸饭店",
    "Blossom House Beijing Houhai": "北京后海花间堂",
    "Hotel Éclat Beijing": "北京怡亨酒店",
    "The PuXuan Hotel and Spa": "北京璞瑄酒店",
    "NUO Hotel Beijing": "北京诺金酒店",
    "Pan Pacific Beijing": "北京泛太平洋酒店",
    "Artyzen Habitat Dongzhimen Beijing": "北京东直门雅辰悦居酒店",
    "Mumian Beijing Daxing International Airport": "北京大兴国际机场木棉花酒店",
    "Hilton Beijing Tongzhou": "北京通州北投希尔顿酒店",
    "Sunworld Dynasty Hotel Beijing Wangfujing": "北京天伦王朝酒店",
    "Peace Hotel Beijing": "北京诺富特和平宾馆",
    "China World Summit Wing, Beijing": "北京国贸大酒店",
    "The Peninsula Beijing": "北京王府半岛酒店",
    "Bvlgari Hotel Beijing": "北京宝格丽酒店",
    "Waldorf Astoria Beijing": "北京华尔道夫酒店",
    "Park Hyatt Beijing": "北京柏悦酒店",
    "Four Seasons Hotel Beijing": "北京四季酒店",
    "The St. Regis Beijing": "北京瑞吉酒店",
    "Rosewood Beijing": "北京瑰丽酒店",
    "Grand Hyatt Beijing": "北京东方君悦大酒店",
    "The Ritz-Carlton, Beijing": "北京丽思卡尔顿酒店",
    "Conrad Beijing": "北京康莱德酒店",
    "InterContinental Beijing Sanlitun": "北京三里屯通盈中心洲际酒店",
}


def _has_chinese(text: str) -> bool:
    return any("\u4e00" <= ch <= "\u9fff" for ch in text)


def _guess_district(name: str) -> str:
    lower = name.lower()
    if any(k in lower for k in ("wangfujing", "dongcheng", "forbidden", "tiananmen", "dongzhimen", "lama", "houhai")):
        return "东城区"
    if any(k in lower for k in ("xidan", "xicheng", "qianmen", "financial", "xizhimen")):
        return "西城区"
    if any(k in lower for k in ("haidian", "zhongguancun", "wudaokou", "summer palace")):
        return "海淀区"
    if any(k in lower for k in ("airport", "capital", "shunyi")):
        return "顺义区"
    if "daxing" in lower:
        return "大兴区"
    if any(k in lower for k in ("tongzhou", "universal")):
        return "通州区"
    if any(k in lower for k in ("fengtai", "south station", "west station")):
        return "丰台区"
    return "朝阳区"


def sync_xotelo_hotels(max_hotels: int = 1000) -> None:
    init_db()
    conn = get_connection()
    cur = conn.cursor()

    # 预加载已有中文名酒店坐标，用于地理近邻匹配
    cur.execute("SELECT id, name, latitude, longitude, district FROM hotels WHERE ctrip_id NOT LIKE 'g%' OR ctrip_id IS NULL")
    zh_pool = [
        (r[0], r[1], float(r[2]), float(r[3]), r[4])
        for r in cur.fetchall()
        if _has_chinese(r[1])
    ]

    inserted = 0
    matched_zh = 0
    updated_existing = 0
    offset = 0
    limit = 30

    with httpx.Client(timeout=15.0) as client:
        while offset < max_hotels:
            try:
                resp = client.get(
                    XOTELO_LIST_URL,
                    params={
                        "location_key": BEIJING_LOCATION_KEY,
                        "limit": limit,
                        "offset": offset,
                        "sort": "best_value",
                    },
                )
                if resp.status_code != 200:
                    print(f"offset={offset} HTTP {resp.status_code}, 停止")
                    break
                items = ((resp.json().get("result") or {}).get("list")) or []
            except Exception as e:
                print(f"offset={offset} 网络波动跳过: {e}")
                time.sleep(0.5)
                offset += limit
                continue

            if not items:
                break

            for item in items:
                name_en = (item.get("name") or "").strip()
                key = (item.get("key") or "").strip()
                if not name_en or not key:
                    continue

                geo = item.get("geo") or {}
                lat = float(geo.get("latitude") or 39.9096)
                lon = float(geo.get("longitude") or 116.4105)
                rev = item.get("review_summary") or {}
                rating = min(5.0, float(rev.get("rating") or 4.6))

                # 1. 优先用知名对照表
                zh_name = KNOWN_ZH_NAMES.get(name_en, "")
                district = _guess_district(name_en)

                # 2. 否则按坐标距离 < 250 米匹配高德中文酒店
                if not zh_name:
                    best_d = 250.0
                    for _, cname, clat, clon, cdist in zh_pool:
                        d = haversine_distance(lat, lon, clat, clon)
                        if d < best_d:
                            best_d = d
                            zh_name = cname
                            district = cdist

                if zh_name:
                    matched_zh += 1
                display_name = zh_name if zh_name else name_en

                cur.execute("SELECT id FROM hotels WHERE ctrip_id = ?", (key,))
                row = cur.fetchone()
                if row is not None:
                    cur.execute(
                        "UPDATE hotels SET name = ?, name_en = ? WHERE id = ?",
                        (display_name, name_en, row[0]),
                    )
                    updated_existing += 1
                else:
                    addr = f"北京市{district} · Xotelo 国际实时源"
                    cur.execute(
                        """
                        INSERT INTO hotels (name, name_en, district, address, star_rating, latitude, longitude, ctrip_id, meituan_id, fliggy_id)
                        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        (display_name, name_en, district, addr, round(rating, 1), lat, lon, key, key, key),
                    )
                    inserted += 1
            conn.commit()
            offset += limit
            time.sleep(0.15)

    cur.execute("SELECT COUNT(*) FROM hotels WHERE ctrip_id LIKE 'g%'")
    total_live = cur.fetchone()[0]
    conn.close()
    print(f"完成！新增 {inserted} 家，更新 {updated_existing} 家，其中成功匹配中文名 {matched_zh} 家，当前库内共 {total_live} 家可实时比价北京酒店。")


if __name__ == "__main__":
    sync_xotelo_hotels(3000)
