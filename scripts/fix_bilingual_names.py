"""
严格清洗所有 Xotelo 实时比价酒店的中文名映射：
- 仅在【已知官方对照表】或【距离 < 150m 且 中英文品牌词严格一致】时保留/匹配中文名。
- 宁缺毋滥：对不上的全部还原为准确的原版英文名 name_en，彻底消除“全季套如家”、“前门大院套如家”等张冠李戴问题。
- 清空旧快照表，确保重新查询时 100% 对应。
"""
import sys
from pathlib import Path
from typing import List, Tuple

ROOT_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT_DIR))

from app.database import get_connection
from app.matcher import haversine_distance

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

# 严格中英品牌词一一对应表：(英文关键词元组, 中文关键词元组)
BRAND_PAIRS: List[Tuple[Tuple[str, ...], Tuple[str, ...]]] = [
    (("home inn", "homeinn"), ("如家",)),
    (("ji hotel", "all season"), ("全季",)),
    (("hanting",), ("汉庭",)),
    (("atour",), ("亚朵",)),
    (("orange crystal", "orange hotel", "orange select"), ("桔子",)),
    (("7 days", "7days"), ("7天", "七天")),
    (("jinjiang inn", "jin jiang"), ("锦江",)),
    (("vienna",), ("维也纳",)),
    (("lavande",), ("丽枫", "麗枫")),
    (("james joyce coffetel", "coffetel"), ("喆啡",)),
    (("greentree",), ("格林豪泰", "格林东方", "格美")),
    (("marriott",), ("万豪",)),
    (("jw marriott",), ("jw万豪", "JW万豪")),
    (("ritz-carlton", "ritz carlton"), ("丽思卡尔顿",)),
    (("st. regis", "st regis"), ("瑞吉",)),
    (("sheraton",), ("喜来登",)),
    (("westin",), ("威斯汀",)),
    (("le meridien", "le méridien"), ("艾美",)),
    (("courtyard",), ("万怡",)),
    (("fairfield",), ("万枫",)),
    (("aloft",), ("雅乐轩",)),
    (("moxy",), ("moxy", "Moxy")),
    (("hilton",), ("希尔顿",)),
    (("doubletree",), ("逸林",)),
    (("hampton",), ("欢朋",)),
    (("conrad",), ("康莱德",)),
    (("waldorf",), ("华尔道夫",)),
    (("hyatt",), ("凯悦", "君悦", "柏悦")),
    (("intercontinental",), ("洲际",)),
    (("crowne plaza",), ("皇冠假日",)),
    (("holiday inn express",), ("智选假日",)),
    (("holiday inn",), ("假日酒店",)),
    (("indigo",), ("英迪格",)),
    (("shangri-la", "shangri la"), ("香格里拉",)),
    (("kerry hotel",), ("嘉里",)),
    (("novotel",), ("诺富特",)),
    (("mercure",), ("美居",)),
    (("ibis",), ("宜必思",)),
    (("sofitel",), ("索菲特",)),
    (("pullman",), ("铂尔曼",)),
    (("mandarin oriental",), ("文华东方",)),
    (("four seasons",), ("四季",)),
    (("kempinski",), ("凯宾斯基",)),
    (("nostalgia",), ("漫心", "秋果")),
    (("citigo",), ("citigo", "CitiGO", "欢阁")),
    (("super 8",), ("速8",)),
    (("motel",), ("莫泰",)),
    (("pai hotel",), ("派酒店", "派柏")),
    (("blossom house",), ("花间堂",)),
    (("jianguo",), ("建国",)),
    (("jinglun",), ("京伦",)),
]


def _has_chinese(text: str) -> bool:
    return any("\u4e00" <= ch <= "\u9fff" for ch in text)


def _match_brand_pair(en_lower: str) -> Tuple[str, ...]:
    for en_keys, zh_keys in BRAND_PAIRS:
        if any(k in en_lower for k in en_keys):
            return zh_keys
    return ()


def main() -> None:
    conn = get_connection()
    cur = conn.cursor()

    # 高德纯中文酒店候选池
    cur.execute("SELECT name, latitude, longitude, district FROM hotels WHERE (ctrip_id NOT LIKE 'g%' OR ctrip_id IS NULL)")
    zh_pool = [
        (r[0], float(r[1]), float(r[2]), r[3])
        for r in cur.fetchall()
        if _has_chinese(r[0])
    ]

    # 读取所有 Xotelo 实时源酒店
    cur.execute("SELECT id, name, name_en, latitude, longitude, district FROM hotels WHERE ctrip_id LIKE 'g%'")
    rows = cur.fetchall()

    fixed_known = 0
    fixed_brand = 0
    reverted_en = 0

    for hid, cur_name, name_en, lat, lon, cur_dist in rows:
        en = (name_en or cur_name or "").strip()
        en_lower = en.lower()

        if en in KNOWN_ZH_NAMES:
            new_name = KNOWN_ZH_NAMES[en]
            fixed_known += 1
        else:
            zh_keys = _match_brand_pair(en_lower)
            matched_zh = ""
            matched_dist = cur_dist
            if zh_keys:
                best_d = 150.0  # 严格 150m 内且品牌词一致
                for cname, clat, clon, cdist in zh_pool:
                    if not any(zk in cname for zk in zh_keys):
                        continue
                    d = haversine_distance(float(lat), float(lon), clat, clon)
                    if d < best_d:
                        best_d = d
                        matched_zh = cname
                        matched_dist = cdist
            if matched_zh:
                new_name = matched_zh
                cur_dist = matched_dist
                fixed_brand += 1
            else:
                # 宁缺毋滥：绝不张冠李戴，保留准确的原版英文名
                new_name = en
                reverted_en += 1

        cur.execute(
            "UPDATE hotels SET name = ?, name_en = ?, district = ? WHERE id = ?",
            (new_name, en, cur_dist, hid),
        )

    # 清空旧价格快照（避免误绑酒店的旧价格残留）
    for tbl in ("price_snapshots_v2", "price_snapshots"):
        try:
            cur.execute(f"DELETE FROM {tbl}")
        except Exception:
            pass

    conn.commit()
    conn.close()
    print(f"清洗完成！总计 {len(rows)} 家：对照表精确匹配 {fixed_known} 家，距离<150m+品牌严格匹配 {fixed_brand} 家，还原准确英文名 {reverted_en} 家。旧快照已清空。")


if __name__ == "__main__":
    main()
