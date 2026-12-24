"""
按大型酒店连锁品牌 & 国际联号关键词，通过高德 API 精准拉取北京全城门店并去重入库。
"""
import os
import sys
import time
from pathlib import Path
import httpx

ROOT_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT_DIR))

from app.database import get_connection, init_db

CHAIN_KEYWORDS = [
    # 万豪国际集团全系列
    "万豪", "丽思卡尔顿", "瑞吉", "宝格丽酒店", "艾迪逊", "W酒店", "豪华精选",
    "喜来登", "威斯汀", "艾美", "万怡", "福朋喜来登", "雅乐轩", "Moxy", "万枫", "源宿", "万豪行政公寓",
    # 希尔顿集团全系列
    "希尔顿", "华尔道夫", "康莱德", "嘉悦里", "格芮精选", "希尔顿逸林", "希尔顿花园", "希尔顿欢朋", "希尔顿惠庭",
    # 洲际酒店集团全系列
    "洲际酒店", "英迪格", "皇冠假日", "假日酒店", "智选假日", "华邑", "逸衡",
    # 凯悦 & 香格里拉 & 雅高
    "凯悦", "柏悦", "君悦", "安达仕", "逸扉",
    "香格里拉", "嘉里大酒店", "今旅",
    "文华东方", "四季酒店", "索菲特", "诺富特", "美居酒店", "宜必思",
    # 华住集团全系列
    "施柏阁", "禧玥", "花间堂", "美仑", "全季酒店", "桔子水晶", "桔子酒店", "漫心", "CitiGO", "城际酒店", "星程", "汉庭", "你好酒店", "怡莱", "海友",
    # 亚朵集团
    "亚朵", "萨和酒店", "轻居",
    # 首旅如家全系列
    "诺金", "建国饭店", "京伦饭店", "和颐", "如家商旅", "如家精选", "如家酒店", "莫泰", "派柏云",
    # 锦江酒店全系列
    "昆仑饭店", "丽笙", "丽亭", "丽筠", "郁锦香", "锦江都城", "维也纳国际", "维也纳酒店", "麗枫", "丽枫", "喆啡", "希岸", "凯里亚德", "康铂", "ZMAX", "潮漫", "锦江之星", "白玉兰酒店", "7天酒店", "派酒店",
    # 格林酒店集团
    "格林豪泰", "格林东方", "格美", "青皮树",
]


def sync_chains_from_amap(amap_key: str) -> int:
    conn = get_connection()
    cur = conn.cursor()
    inserted = 0
    url = "https://restapi.amap.com/v3/place/text"

    with httpx.Client(timeout=10.0) as client:
        for kw in CHAIN_KEYWORDS:
            page = 1
            while page <= 20:
                try:
                    resp = client.get(
                        url,
                        params={
                            "key": amap_key,
                            "keywords": kw,
                            "types": "100100",
                            "city": "北京",
                            "citylimit": "true",
                            "offset": 25,
                            "page": page,
                            "extensions": "all",
                        },
                    )
                    data = resp.json()
                except Exception as e:
                    print(f"[{kw}] 第{page}页网络波动，跳过继续: {e}")
                    time.sleep(1.0)
                    break
                if data.get("status") != "1":
                    print(f"[{kw}] API 异常: {data.get('info')}")
                    break
                pois = data.get("pois") or []
                if not pois:
                    break

                for poi in pois:
                    name = poi.get("name", "").strip()
                    adname = poi.get("adname") or "北京市"
                    if isinstance(adname, list):
                        adname = "北京市"
                    addr = poi.get("address") or f"北京市{adname}"
                    if isinstance(addr, list):
                        addr = f"北京市{adname}"
                    loc = poi.get("location", "116.4074,39.9042").split(",")
                    lon, lat = float(loc[0]), float(loc[1])
                    biz_ext = poi.get("biz_ext") or {}
                    rating_raw = biz_ext.get("rating")
                    rating = float(rating_raw) if rating_raw and not isinstance(rating_raw, list) else 4.6
                    poi_id = poi.get("id", "")

                    cur.execute("SELECT id FROM hotels WHERE name = ?", (name,))
                    if cur.fetchone() is None:
                        cur.execute(
                            """
                            INSERT INTO hotels (name, district, address, star_rating, latitude, longitude, ctrip_id, meituan_id, fliggy_id)
                            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                            """,
                            (name, adname, addr, rating, lat, lon, f"ct_{poi_id}", f"mt_{poi_id}", f"fg_{poi_id}"),
                        )
                        inserted += 1
                conn.commit()
                if len(pois) < 25:
                    break
                page += 1
                time.sleep(0.36)
            time.sleep(0.36)
    conn.close()
    return inserted


if __name__ == "__main__":
    init_db()
    key = os.getenv("AMAP_KEY", "").strip()
    if not key:
        print("请设置环境变量 AMAP_KEY")
        sys.exit(1)
    added = sync_chains_from_amap(key)
    print(f"品牌专项同步完成，本次新增 {added} 家北京连锁/国际联号酒店。")
