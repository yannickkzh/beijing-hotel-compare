import re
from typing import Optional
from urllib.parse import quote

from app.models import HotelBase, Platform

_NUMERIC_ID_RE = re.compile(r"^\d+$")


def is_real_platform_id(raw_id: Optional[str]) -> bool:
    """仅当平台 ID 为非空纯数字时视为真实平台 ID（排除 ct_*/mt_*/fg_* 占位前缀）。"""
    if not raw_id:
        return False
    return bool(_NUMERIC_ID_RE.fullmatch(raw_id))


def build_ctrip_booking_url(hotel: HotelBase, checkin: str, checkout: str) -> str:
    """生成携程酒店详情页或已验证免登录墙的移动端搜索落地页 URL。"""
    ci = quote(checkin, safe="-")
    co = quote(checkout, safe="-")
    if is_real_platform_id(hotel.ctrip_id):
        return f"https://hotels.ctrip.com/hotels/{hotel.ctrip_id}.html?checkin={ci}&checkout={co}"
    kw = quote(hotel.name, safe="")
    return f"https://m.ctrip.com/webapp/hotel/?city=1&checkin={ci}&checkout={co}&keyword={kw}"


def build_meituan_booking_url(hotel: HotelBase, checkin: str, checkout: str) -> str:
    """生成美团酒店详情页或已验证免登录墙的 H5 搜索落地页 URL。"""
    ci = quote(checkin, safe="-")
    co = quote(checkout, safe="-")
    if is_real_platform_id(hotel.meituan_id):
        return f"https://hotel.meituan.com/{hotel.meituan_id}/?checkIn={ci}&checkOut={co}"
    kw = quote(hotel.name, safe="")
    return (
        "https://i.meituan.com/awp/h5/hotel/search/search.html"
        f"?cityId=1&checkIn={ci}&checkOut={co}&keyword={kw}"
    )


def build_fliggy_booking_url(hotel: HotelBase, checkin: str, checkout: str) -> str:
    """生成飞猪酒店详情页或已验证免登录墙的酒店搜索落地页 URL。"""
    ci = quote(checkin, safe="-")
    co = quote(checkout, safe="-")
    if is_real_platform_id(hotel.fliggy_id):
        return f"https://hotel.fliggy.com/hotel_detail2.htm?shid={hotel.fliggy_id}&checkIn={ci}&checkOut={co}"
    kw = quote(hotel.name, safe="")
    return (
        "https://www.fliggy.com/jiudian/"
        f"?cityName=%E5%8C%97%E4%BA%AC&checkIn={ci}&checkOut={co}&keywords={kw}"
    )


def build_booking_url(
    platform: Platform, hotel: HotelBase, checkin: str, checkout: str
) -> str:
    """根据平台类型生成可用的预订/核价跳转链接。"""
    if platform == Platform.CTRIP:
        return build_ctrip_booking_url(hotel, checkin, checkout)
    if platform == Platform.MEITUAN:
        return build_meituan_booking_url(hotel, checkin, checkout)
    if platform == Platform.FLIGGY:
        return build_fliggy_booking_url(hotel, checkin, checkout)
    raise ValueError(f"Unsupported platform: {platform}")
