import math
import re
from collections import defaultdict
from difflib import SequenceMatcher
from typing import List
from app.models import (
    BedType,
    CancelPolicy,
    NormalizedRoomQuote,
    RawRoomQuote,
    RoomComparisonGroup,
)


def haversine_distance(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    """计算两个经纬度坐标之间的球面距离（单位：米）"""
    r = 6371000.0
    phi1, phi2 = math.radians(lat1), math.radians(lat2)
    dphi = math.radians(lat2 - lat1)
    dlambda = math.radians(lon2 - lon1)
    a = math.sin(dphi / 2) ** 2 + math.cos(phi1) * math.cos(phi2) * math.sin(dlambda / 2) ** 2
    return 2 * r * math.atan2(math.sqrt(a), math.sqrt(1 - a))


def name_similarity(name_a: str, name_b: str) -> float:
    """计算清洗后的酒店名称相似度（0.0 ~ 1.0），结合序列相似度与字符集合重合度"""
    clean_a = re.sub(r"[()（）\s\-·]", "", name_a.lower())
    clean_b = re.sub(r"[()（）\s\-·]", "", name_b.lower())
    seq_sim = SequenceMatcher(None, clean_a, clean_b).ratio()
    set_a, set_b = set(clean_a), set(clean_b)
    jaccard = len(set_a & set_b) / len(set_a | set_b) if (set_a | set_b) else 0.0
    return max(seq_sim, jaccard)


def is_same_hotel(
    name_a: str, lat_a: float, lon_a: float,
    name_b: str, lat_b: float, lon_b: float,
    max_distance_m: float = 200.0,
    min_name_sim: float = 0.65,
) -> bool:
    """判断跨平台酒店是否为同一实体：距离 < 200m 且名称相似度达标"""
    dist = haversine_distance(lat_a, lon_a, lat_b, lon_b)
    if dist > max_distance_m:
        return False
    return name_similarity(name_a, name_b) >= min_name_sim


def _extract_bed_type(text: str) -> BedType:
    if any(k in text for k in ("家庭", "亲子", "三人")):
        return BedType.FAMILY
    if any(k in text for k in ("双床", "两张床", "标间", "标准间")):
        return BedType.TWIN
    if any(k in text for k in ("大床", "特大床", "圆床", "单人床")):
        return BedType.KING
    return BedType.OTHER


def _extract_breakfast(text: str) -> int:
    if any(k in text for k in ("双早", "2份早餐", "含2早", "两份早餐")):
        return 2
    if any(k in text for k in ("单早", "1份早餐", "含1早", "含早")):
        return 1
    return 0


def _extract_cancel_policy(text: str) -> CancelPolicy:
    if any(k in text for k in ("不可取消", "不可退", "特惠不退")):
        return CancelPolicy.NON_REFUNDABLE
    if any(k in text for k in ("限时取消", "部分可退")):
        return CancelPolicy.PARTIAL
    return CancelPolicy.FREE


def _extract_window(text: str) -> bool:
    if any(k in text for k in ("无窗", "暗窗")):
        return False
    return True


def normalize_room_quote(raw: RawRoomQuote) -> NormalizedRoomQuote:
    """将各平台原始房型名称清洗为标准结构化房型"""
    text = raw.raw_room_name
    bed_type = _extract_bed_type(text)
    breakfast = _extract_breakfast(text)
    cancel_policy = _extract_cancel_policy(text)
    has_window = _extract_window(text)

    window_label = "有窗" if has_window else "无窗"
    breakfast_label = f"{breakfast}早" if breakfast > 0 else "无早"
    standard_key = f"{bed_type.value} | {breakfast_label} | {cancel_policy.value} | {window_label}"

    return NormalizedRoomQuote(
        **raw.model_dump(),
        bed_type=bed_type,
        breakfast_count=breakfast,
        cancel_policy=cancel_policy,
        has_window=has_window,
        standard_key=standard_key,
    )


def group_and_compare(quotes: List[NormalizedRoomQuote]) -> List[RoomComparisonGroup]:
    """按标准房型分组，计算最低价、最高价及节省金额"""
    buckets: dict[str, List[NormalizedRoomQuote]] = defaultdict(list)
    for q in quotes:
        buckets[q.standard_key].append(q)

    groups: List[RoomComparisonGroup] = []
    for key, items in buckets.items():
        sorted_items = sorted(items, key=lambda x: x.price)
        lowest = sorted_items[0]
        highest = sorted_items[-1]
        groups.append(
            RoomComparisonGroup(
                standard_key=key,
                bed_type=lowest.bed_type,
                breakfast_count=lowest.breakfast_count,
                cancel_policy=lowest.cancel_policy,
                has_window=lowest.has_window,
                lowest_price=lowest.price,
                highest_price=highest.price,
                savings=round(highest.price - lowest.price, 2),
                lowest_platform=lowest.platform,
                quotes=sorted_items,
            )
        )

    groups.sort(key=lambda g: g.lowest_price)
    return groups
