import sqlite3
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple
from app.geo_data import (
    BEIJING_ADMIN_DISTRICTS,
    LANDMARK_ANCHORS,
    SUBWAY_LINES,
    calc_distance_km,
    calc_distance_to_point_km,
    find_nearest_subway,
    get_subway_lines_with_stations,
    normalize_district,
    resolve_subway_station,
)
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
    """初始化北京酒店基准库表结构（兼容 Vercel 等只读 Serverless 文件系统）"""
    try:
        conn = get_connection()
        cur = conn.cursor()
        cur.execute(
            """
            CREATE TABLE IF NOT EXISTS hotels (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                name TEXT NOT NULL,
                name_en TEXT DEFAULT '',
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
        # 兼容已有数据库：自动补充 name_en 列
        cur.execute("PRAGMA table_info(hotels)")
        cols = {r[1] for r in cur.fetchall()}
        if "name_en" not in cols:
            cur.execute("ALTER TABLE hotels ADD COLUMN name_en TEXT DEFAULT ''")

        # 按 (hotel_id, checkin, checkout) 隔离价格快照，防止不同日期串价
        cur.execute(
            """
            CREATE TABLE IF NOT EXISTS price_snapshots_v2 (
                hotel_id INTEGER NOT NULL,
                checkin TEXT NOT NULL,
                checkout TEXT NOT NULL,
                lowest_price REAL NOT NULL,
                source TEXT NOT NULL,
                updated_at REAL NOT NULL,
                PRIMARY KEY (hotel_id, checkin, checkout)
            )
            """
        )
        conn.commit()
        conn.close()
    except sqlite3.OperationalError:
        pass


def _format_updated_label(ts: float) -> str:
    diff = max(0, int(time.time() - ts))
    if diff < 60:
        return "刚刚更新"
    if diff < 3600:
        return f"{diff // 60}分钟前"
    if diff < 86400:
        return f"{diff // 3600}小时前"
    return f"{diff // 86400}天前"


def save_price_snapshot(
    hotel_id: int,
    lowest_price: float,
    source: str = "实时报价",
    checkin: str = "",
    checkout: str = "",
) -> None:
    if not checkin or not checkout:
        return
    try:
        conn = get_connection()
        try:
            conn.execute(
                """
                INSERT INTO price_snapshots_v2 (hotel_id, checkin, checkout, lowest_price, source, updated_at)
                VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT(hotel_id, checkin, checkout) DO UPDATE SET
                    lowest_price = excluded.lowest_price,
                    source = excluded.source,
                    updated_at = excluded.updated_at
                """,
                (hotel_id, checkin, checkout, float(lowest_price), source, time.time()),
            )
            conn.commit()
        finally:
            conn.close()
    except sqlite3.OperationalError:
        pass


def _load_snapshots_map(
    conn: sqlite3.Connection,
    checkin: str = "",
    checkout: str = "",
) -> Dict[int, Tuple[float, str, float]]:
    if not checkin or not checkout:
        return {}
    try:
        cur = conn.cursor()
        cur.execute(
            "SELECT hotel_id, lowest_price, source, updated_at FROM price_snapshots_v2 WHERE checkin = ? AND checkout = ?",
            (checkin, checkout),
        )
        return {int(r[0]): (float(r[1]), str(r[2]), float(r[3])) for r in cur.fetchall()}
    except sqlite3.OperationalError:
        return {}


def _row_to_hotel(
    row: sqlite3.Row,
    anchor: str = "tiananmen",
    snapshots: Optional[Dict[int, Tuple[float, str, float]]] = None,
    custom_point: Optional[Tuple[float, float]] = None,
) -> HotelBase:
    d = dict(row)
    brand, star_tier, price_tier, est_price = _classify_hotel(d["name"], d["star_rating"])
    if custom_point is not None:
        dist_km = calc_distance_to_point_km(d["latitude"], d["longitude"], custom_point[0], custom_point[1])
    else:
        dist_km = calc_distance_km(d["latitude"], d["longitude"], anchor)
    nearest_subway, subway_lines, _ = find_nearest_subway(d["latitude"], d["longitude"])

    cached_price: Optional[float] = None
    price_source = "参考档位价"
    updated_label: Optional[str] = None
    if snapshots and d["id"] in snapshots:
        snap_price, snap_src, snap_ts = snapshots[d["id"]]
        cached_price = snap_price
        price_source = snap_src or "快照价"
        updated_label = _format_updated_label(snap_ts)

    return HotelBase(
        **d,
        brand=brand,
        star_tier=star_tier,
        price_tier=price_tier,
        est_price=est_price,
        distance_km=dist_km,
        nearest_subway=nearest_subway,
        subway_lines=subway_lines,
        cached_lowest_price=cached_price,
        price_source=price_source,
        price_updated_label=updated_label,
    )


PRICE_TIER_OPTIONS: List[str] = [
    "¥200以下",
    "¥250以下",
    "¥300以下",
    "¥350以下",
    "¥400以下",
    "¥450以下",
    "¥500以下",
    "¥600以下",
    "¥800以下",
    "¥1000以下",
    "¥1200以下",
    "¥1200以上",
]


def _match_price_tier(price: float, price_tier: str) -> bool:
    if not price_tier:
        return True
    if price_tier == "¥1200以上":
        return price >= 1200
    if price_tier.startswith("¥") and price_tier.endswith("以下"):
        try:
            upper = float(price_tier[1:-2])
            return price <= upper
        except ValueError:
            return True
    # 兼容旧区间筛选参数
    if price_tier == "¥300-600":
        return 300 <= price <= 600
    if price_tier == "¥600-1200":
        return 600 <= price <= 1200
    return True


def search_hotels_paged(
    query: str = "",
    district: str = "",
    brand: str = "",
    star_tier: str = "",
    price_tier: str = "",
    subway_line: str = "",
    subway_station: str = "",
    min_rating: Optional[float] = None,
    anchor: str = "tiananmen",
    max_distance_km: Optional[float] = None,
    sort: str = "recommended",
    live_only: bool = False,
    checkin: str = "",
    checkout: str = "",
    limit: int = 100,
    offset: int = 0,
) -> Tuple[List[HotelBase], int]:
    """按 4 维度 + 地铁线/站点 + 评分 + 距离 + 中英文关键词筛选北京酒店并支持排序，返回 (当前页切片, 真实命中总数)。"""
    custom_point: Optional[Tuple[float, float]] = None
    if subway_station:
        station_info = resolve_subway_station(subway_line, subway_station)
        if station_info is not None:
            custom_point = (station_info[1], station_info[2])

    conn = get_connection()
    try:
        cur = conn.cursor()
        sql = "SELECT * FROM hotels WHERE 1=1"
        params: list = []
        if live_only:
            sql += " AND ctrip_id LIKE 'g%'"
        if query:
            escaped_q = (
                query.replace("\\", "\\\\")
                .replace("%", "\\%")
                .replace("_", "\\_")
            )
            sql += " AND (name LIKE ? ESCAPE '\\' OR COALESCE(name_en, '') LIKE ? ESCAPE '\\' OR address LIKE ? ESCAPE '\\' OR district LIKE ? ESCAPE '\\')"
            like_q = f"%{escaped_q}%"
            params.extend([like_q, like_q, like_q, like_q])
        sql += " ORDER BY (CASE WHEN ctrip_id LIKE 'g%' THEN 0 ELSE 1 END) ASC, star_rating DESC, id ASC"
        cur.execute(sql, params)
        rows = cur.fetchall()
        snapshots = _load_snapshots_map(conn, checkin=checkin, checkout=checkout)
    finally:
        conn.close()

    matched: List[HotelBase] = []
    for row in rows:
        h = _row_to_hotel(row, anchor=anchor, snapshots=snapshots, custom_point=custom_point)
        if district and h.district != district and normalize_district(h.district) != district:
            continue
        if brand and h.brand != brand:
            continue
        if star_tier and h.star_tier != star_tier:
            continue
        if price_tier:
            effective_price = h.cached_lowest_price if h.cached_lowest_price is not None else float(h.est_price)
            if not _match_price_tier(effective_price, price_tier):
                continue
        if min_rating is not None and h.star_rating < min_rating:
            continue
        if subway_line and not subway_station and subway_line not in h.subway_lines:
            continue
        if custom_point is not None and max_distance_km is None:
            # 选中具体地铁站但未指定距离时，默认仅展示该站 3 公里内门店
            if h.distance_km is None or h.distance_km > 3.0:
                continue
        if max_distance_km is not None and (h.distance_km is None or h.distance_km > max_distance_km):
            continue
        matched.append(h)

    if sort == "price_asc":
        # 真实快照价优先排在前面，其次有实时比价源的门店，最后才是无实时源门店
        matched.sort(key=lambda x: (
            0 if x.cached_lowest_price is not None else (1 if (x.ctrip_id or "").startswith("g") else 2),
            x.cached_lowest_price if x.cached_lowest_price is not None else x.est_price,
            -x.star_rating,
            x.id,
        ))
    elif sort == "price_desc":
        matched.sort(key=lambda x: (
            0 if x.cached_lowest_price is not None else (1 if (x.ctrip_id or "").startswith("g") else 2),
            -(x.cached_lowest_price if x.cached_lowest_price is not None else x.est_price),
            -x.star_rating,
            x.id,
        ))
    elif sort == "distance_asc":
        matched.sort(key=lambda x: (x.distance_km if x.distance_km is not None else 9999.0, -x.star_rating, x.id))
    elif sort == "rating_desc":
        matched.sort(key=lambda x: (-x.star_rating, x.distance_km if x.distance_km is not None else 9999.0, x.id))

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


def get_analytics_summary() -> Dict[str, Any]:
    """实时统计北京酒店分销库与价格快照的行业分析指标（供作品集 KPI 看板使用）。"""
    conn = get_connection()
    try:
        cur = conn.cursor()
        cur.execute("SELECT COUNT(*) FROM hotels")
        total_hotels = int(cur.fetchone()[0])

        cur.execute("SELECT COUNT(*) FROM hotels WHERE ctrip_id LIKE 'g%'")
        live_hotels = int(cur.fetchone()[0])

        cur.execute("SELECT name, district, star_rating FROM hotels")
        all_rows = cur.fetchall()

        district_counts: Dict[str, int] = {}
        tier_counts: Dict[str, int] = {}
        for r in all_rows:
            d_norm = normalize_district(r[1])
            district_counts[d_norm] = district_counts.get(d_norm, 0) + 1
            _, star_tier, _, _ = _classify_hotel(r[0], float(r[2]))
            tier_counts[star_tier] = tier_counts.get(star_tier, 0) + 1

        snapshot_count = 0
        avg_snapshot_price = 0.0
        channel_wins: Dict[str, int] = {}
        try:
            cur.execute("SELECT lowest_price, source FROM price_snapshots_v2")
            snap_rows = cur.fetchall()
            snapshot_count = len(snap_rows)
            if snap_rows:
                avg_snapshot_price = round(sum(float(x[0]) for x in snap_rows) / snapshot_count, 0)
                for _, src in snap_rows:
                    label = str(src or "Other")
                    channel_wins[label] = channel_wins.get(label, 0) + 1
        except sqlite3.OperationalError:
            pass
    finally:
        conn.close()

    top_districts = sorted(district_counts.items(), key=lambda x: -x[1])[:10]
    return {
        "total_hotels": total_hotels,
        "live_hotels": live_hotels,
        "district_count": len(BEIJING_ADMIN_DISTRICTS),
        "group_count": len(BRAND_RULES),
        "snapshot_count": snapshot_count,
        "avg_snapshot_price": avg_snapshot_price,
        "channel_wins": [
            {"channel": k, "wins": v}
            for k, v in sorted(channel_wins.items(), key=lambda x: -x[1])
        ],
        "district_distribution": [
            {"district": k, "count": v} for k, v in top_districts
        ],
        "tier_distribution": [
            {"tier": k, "count": v} for k, v in tier_counts.items()
        ],
    }


def get_filter_options() -> Dict[str, Any]:
    return {
        "districts": BEIJING_ADMIN_DISTRICTS,
        "subway_lines": list(SUBWAY_LINES.keys()),
        "subway_map": get_subway_lines_with_stations(),
        "brands": [b for b, _ in BRAND_RULES] + ["其他/独立酒店"],
        "star_tiers": ["奢华五星", "高端四星/五星", "舒适中端", "经济连锁"],
        "price_tiers": PRICE_TIER_OPTIONS,
        "rating_options": [
            {"label": "4.8分以上 超棒", "value": 4.8},
            {"label": "4.5分以上 很好", "value": 4.5},
            {"label": "4.0分以上 好", "value": 4.0},
        ],
        "anchors": LANDMARK_ANCHORS,
        "distance_options": [
            {"label": "500米内", "value": 0.5},
            {"label": "1公里内", "value": 1},
            {"label": "2公里内", "value": 2},
            {"label": "3公里内", "value": 3},
            {"label": "5公里内", "value": 5},
            {"label": "10公里内", "value": 10},
        ],
    }
