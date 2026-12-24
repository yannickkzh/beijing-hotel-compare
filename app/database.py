import sqlite3
from pathlib import Path
from typing import Dict, List, Optional, Tuple
from app.models import HotelBase, HotelSuggestion

DB_PATH = Path(__file__).resolve().parent.parent / "beijing_hotels.db"

BRAND_RULES: List[Tuple[str, Tuple[str, ...]]] = [
    ("万豪集团(万豪/丽思/万怡/万枫等)", ("万豪", "丽思卡尔顿", "瑞吉", "宝格丽", "艾迪逊", "W酒店", "豪华精选", "喜来登", "威斯汀", "艾美", "万怡", "福朋", "雅乐轩", "Moxy", "万枫", "源宿")),
    ("希尔顿集团(希尔顿/欢朋/花园等)", ("希尔顿", "华尔道夫", "康莱德", "嘉悦里", "格芮", "逸林", "欢朋", "惠庭")),
    ("洲际集团(洲际/皇冠/智选假日等)", ("洲际", "英迪格", "皇冠假日", "假日酒店", "智选假日", "华邑", "逸衡")),
    ("凯悦集团(凯悦/柏悦/君悦/逸扉)", ("凯悦", "柏悦", "君悦", "安达仕", "逸扉")),
    ("香格里拉集团(香格里拉/嘉里/今旅)", ("香格里拉", "嘉里大酒店", "今旅")),
    ("雅高集团(索菲特/诺富特/美居/宜必思)", ("索菲特", "诺富特", "美居", "宜必思")),
    ("奢华独立(文华东方/四季/悉昙/诺金)", ("文华东方", "四季", "悉昙", "诺金")),
    ("华住集团(全季/汉庭/桔子/漫心等)", ("全季", "汉庭", "桔子", "漫心", "CitiGO", "城际", "星程", "你好酒店", "怡莱", "海友", "施柏阁", "禧玥", "花间堂", "美仑")),
    ("亚朵集团(亚朵/萨和/轻居)", ("亚朵", "萨和", "轻居")),
    ("首旅如家(如家/和颐/建国等)", ("如家", "和颐", "建国", "京伦", "莫泰", "派柏云")),
    ("锦江集团(维也纳/丽枫/喆啡/7天等)", ("锦江", "维也纳", "丽枫", "麗枫", "喆啡", "希岸", "凯里亚德", "康铂", "ZMAX", "潮漫", "白玉兰", "7天", "七天", "派酒店", "丽笙", "丽亭", "丽筠", "郁锦香", "昆仑")),
    ("格林集团(格林豪泰/格林东方)", ("格林豪泰", "格林东方", "格美", "青皮树")),
]


def _classify_hotel(name: str, star_rating: float) -> Tuple[str, str, str, int]:
    """根据酒店名称与评分自动识别：品牌、星级档次、价格区间、预估均价"""
    brand = "其他/独立酒店"
    for b_name, keywords in BRAND_RULES:
        if any(k in name for k in keywords):
            brand = b_name
            break

    if any(k in name for k in ("丽思", "宝格丽", "柏悦", "四季", "文华东方", "悉昙", "瑞吉", "华尔道夫")):
        return brand, "奢华五星", "¥1200以上", 2200
    if any(k in name for k in ("万豪", "希尔顿", "洲际", "凯悦", "香格里拉", "皇冠假日", "威斯汀", "君悦", "希尔顿", "诺金", "凯宾斯基", "铂尔曼", "朗豪", "大酒店", "饭店")):
        return brand, "高端四星/五星", "¥600-1200", 880
    if any(k in name for k in ("亚朵", "全季", "桔子", "维也纳", "丽枫", "美居", "智选假日")):
        return brand, "舒适中端", "¥300-600", 450
    if any(k in name for k in ("汉庭", "如家", "7天", "七天", "锦江之星", "快捷", "宾馆", "招待所")):
        return brand, "经济连锁", "¥300以下", 240

    if star_rating >= 4.8:
        return brand, "高端四星/五星", "¥600-1200", 780
    if star_rating >= 4.5:
        return brand, "舒适中端", "¥300-600", 420
    return brand, "经济连锁", "¥300以下", 260


def get_connection() -> sqlite3.Connection:
    conn = sqlite3.connect(str(DB_PATH))
    conn.row_factory = sqlite3.Row
    return conn


def init_db() -> None:
    """初始化北京酒店基准库表结构"""
    conn = get_connection()
    cur = conn.cursor()
    cur.execute(
        """
        CREATE TABLE IF NOT EXISTS hotels (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT NOT NULL,
            district TEXT NOT NULL,
            address TEXT NOT NULL,
            star_rating REAL NOT NULL,
            latitude REAL NOT NULL,
            longitude REAL NOT NULL,
            ctrip_id TEXT,
            meituan_id TEXT,
            fliggy_id TEXT
        )
        """
    )
    conn.commit()
    conn.close()


def _row_to_hotel(row: sqlite3.Row) -> HotelBase:
    d = dict(row)
    brand, star_tier, price_tier, est_price = _classify_hotel(d["name"], d["star_rating"])
    return HotelBase(
        **d,
        brand=brand,
        star_tier=star_tier,
        price_tier=price_tier,
        est_price=est_price,
    )


def search_hotels_paged(
    query: str = "",
    district: str = "",
    brand: str = "",
    star_tier: str = "",
    price_tier: str = "",
    limit: int = 100,
    offset: int = 0,
) -> Tuple[List[HotelBase], int]:
    """按 4 维度+关键词筛选北京酒店，返回 (当前页切片, 真实命中总数)。"""
    conn = get_connection()
    try:
        cur = conn.cursor()
        sql = "SELECT * FROM hotels WHERE 1=1"
        params: list = []
        if query:
            escaped_q = (
                query.replace("\\", "\\\\")
                .replace("%", "\\%")
                .replace("_", "\\_")
            )
            sql += " AND (name LIKE ? ESCAPE '\\' OR address LIKE ? ESCAPE '\\' OR district LIKE ? ESCAPE '\\')"
            like_q = f"%{escaped_q}%"
            params.extend([like_q, like_q, like_q])
        if district:
            sql += " AND district = ?"
            params.append(district)
        sql += " ORDER BY star_rating DESC, id ASC"
        cur.execute(sql, params)
        rows = cur.fetchall()
    finally:
        conn.close()

    matched: List[HotelBase] = []
    for row in rows:
        h = _row_to_hotel(row)
        if brand and h.brand != brand:
            continue
        if star_tier and h.star_tier != star_tier:
            continue
        if price_tier and h.price_tier != price_tier:
            continue
        matched.append(h)

    total = len(matched)
    safe_offset = max(0, offset)
    safe_limit = max(0, limit)
    return matched[safe_offset : safe_offset + safe_limit], total


def search_hotels(
    query: str = "",
    district: str = "",
    brand: str = "",
    star_tier: str = "",
    price_tier: str = "",
    limit: int = 100,
) -> List[HotelBase]:
    hotels, _ = search_hotels_paged(
        query=query,
        district=district,
        brand=brand,
        star_tier=star_tier,
        price_tier=price_tier,
        limit=limit,
        offset=0,
    )
    return hotels


def _hotel_to_suggestion(h: HotelBase, match_type: str) -> HotelSuggestion:
    return HotelSuggestion(
        id=h.id,
        name=h.name,
        district=h.district,
        address=h.address,
        brand=h.brand,
        star_tier=h.star_tier,
        price_tier=h.price_tier,
        est_price=h.est_price,
        star_rating=h.star_rating,
        match_type=match_type,
    )


def suggest_hotels(query: str = "", limit: int = 10) -> List[HotelSuggestion]:
    """搜索框联想建议：空查询返回多商圈高分热门酒店，非空查询按名称/商圈/品牌/地址分级排序。"""
    if limit <= 0:
        return []

    q = (query or "").strip()
    conn = get_connection()
    try:
        cur = conn.cursor()
        if not q:
            cur.execute("SELECT * FROM hotels ORDER BY star_rating DESC, id ASC LIMIT ?", (max(limit * 20, 200),))
        else:
            cur.execute("SELECT * FROM hotels ORDER BY star_rating DESC, id ASC")
        rows = cur.fetchall()
    finally:
        conn.close()

    if not q:
        picked: List[HotelSuggestion] = []
        seen_districts = set()
        fallback_pool: List[HotelBase] = []
        for row in rows:
            h = _row_to_hotel(row)
            if h.district not in seen_districts:
                seen_districts.add(h.district)
                picked.append(_hotel_to_suggestion(h, "hot"))
                if len(picked) >= limit:
                    return picked
            else:
                fallback_pool.append(h)
        for h in fallback_pool:
            picked.append(_hotel_to_suggestion(h, "hot"))
            if len(picked) >= limit:
                break
        return picked

    q_lower = q.lower()
    ranked: List[Tuple[int, float, int, HotelBase, str]] = []
    for row in rows:
        h = _row_to_hotel(row)
        name_l = h.name.lower()
        district_l = h.district.lower()
        brand_l = h.brand.lower()
        address_l = h.address.lower()

        if name_l == q_lower:
            rank, mtype = 0, "name"
        elif name_l.startswith(q_lower):
            rank, mtype = 1, "name"
        elif q_lower in name_l:
            rank, mtype = 2, "name"
        elif q_lower in district_l:
            rank, mtype = 3, "district"
        elif q_lower in brand_l:
            rank, mtype = 4, "brand"
        elif q_lower in address_l:
            rank, mtype = 5, "address"
        else:
            continue

        ranked.append((rank, -h.star_rating, h.id, h, mtype))

    ranked.sort(key=lambda item: (item[0], item[1], item[2]))
    return [_hotel_to_suggestion(item[3], item[4]) for item in ranked[:limit]]


def get_hotel_by_id(hotel_id: int) -> Optional[HotelBase]:
    conn = get_connection()
    cur = conn.cursor()
    cur.execute("SELECT * FROM hotels WHERE id = ?", (hotel_id,))
    row = cur.fetchone()
    conn.close()
    return _row_to_hotel(row) if row else None


def get_districts() -> List[str]:
    conn = get_connection()
    cur = conn.cursor()
    cur.execute("SELECT DISTINCT district FROM hotels ORDER BY district")
    rows = [r[0] for r in cur.fetchall()]
    conn.close()
    return rows


get_all_districts = get_districts


def get_filter_options() -> Dict[str, List[str]]:
    return {
        "districts": get_districts(),
        "brands": [b for b, _ in BRAND_RULES] + ["其他/独立酒店"],
        "star_tiers": ["奢华五星", "高端四星/五星", "舒适中端", "经济连锁"],
        "price_tiers": ["¥300以下", "¥300-600", "¥600-1200", "¥1200以上"],
    }
