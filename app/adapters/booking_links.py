"""
国际主流酒店预订平台精确跳转链接生成器：
- 对于绑定了 Xotelo hotel_key（如 g294212-d305370）的酒店，可直接生成 100% 精确对应的
  TripAdvisor 官方单店详情页 URL（https://www.tripadvisor.com/Hotel_Review-g294212-d305370.html）。
- Booking.com / Trip.com / Agoda 优先使用纯净的 name_en 英文全名（无英文名再用中文名），
  避免“中文名 + Beijing”混拼导致搜索匹配歪掉。
"""
import re
from typing import Optional
from urllib.parse import quote

from app.models import HotelBase, Platform

_REAL_ID_RE = re.compile(r"^\d{3,}$")
_XOTELO_KEY_RE = re.compile(r"^(g\d+)-(d\d+)$")


def is_real_platform_id(raw_id: Optional[str]) -> bool:
    if not raw_id:
        return False
    return bool(_REAL_ID_RE.match(raw_id.strip()))


def build_tripadvisor_detail_url(hotel_key: Optional[str]) -> Optional[str]:
    """根据 Xotelo/TripAdvisor hotel_key 生成 100% 精确的单店详情页 URL。"""
    if not hotel_key:
        return None
    m = _XOTELO_KEY_RE.match(hotel_key.strip())
    if not m:
        return None
    return f"https://www.tripadvisor.com/Hotel_Review-{m.group(1)}-{m.group(2)}.html"


def _best_keyword(hotel: HotelBase) -> str:
    en = (hotel.name_en or "").strip()
    if en:
        return en
    return (hotel.name or "").strip()


def build_booking_com_url(hotel: HotelBase, checkin: str, checkout: str) -> str:
    ci = quote(checkin, safe="-")
    co = quote(checkout, safe="-")
    kw = quote(_best_keyword(hotel), safe="")
    return (
        f"https://www.booking.com/searchresults.zh-cn.html"
        f"?ss={kw}&checkin={ci}&checkout={co}&group_adults=2&no_rooms=1&selected_currency=CNY"
    )


def build_trip_com_url(hotel: HotelBase, checkin: str, checkout: str) -> str:
    ci = quote(checkin, safe="-")
    co = quote(checkout, safe="-")
    kw = quote(_best_keyword(hotel), safe="")
    return (
        f"https://www.trip.com/hotels/list"
        f"?city=1&cityName=Beijing&checkin={ci}&checkout={co}&keyword={kw}&curr=CNY"
    )


def build_agoda_url(hotel: HotelBase, checkin: str, checkout: str) -> str:
    ci = quote(checkin, safe="-")
    co = quote(checkout, safe="-")
    kw = quote(_best_keyword(hotel), safe="")
    return (
        f"https://www.agoda.com/zh-cn/search"
        f"?city=16440&checkIn={ci}&checkOut={co}&rooms=1&adults=2&textToSearch={kw}&currencyCode=CNY"
    )


def build_google_hotels_booking_url(hotel: HotelBase, checkin: str, checkout: str) -> str:
    # 优先精确跳转 TripAdvisor 官方单店详情页，确保 100% 命中同一家酒店
    ta_url = build_tripadvisor_detail_url(hotel.ctrip_id)
    if ta_url:
        return ta_url
    kw = quote(f"{_best_keyword(hotel)} {checkin} to {checkout}", safe="")
    return f"https://www.google.com/travel/hotels?q={kw}&hl=zh-CN&gl=CN&curr=CNY"


def build_booking_url(
    platform: Platform, hotel: HotelBase, checkin: str, checkout: str
) -> str:
    if platform == Platform.BOOKING:
        return build_booking_com_url(hotel, checkin, checkout)
    if platform == Platform.TRIP_COM:
        return build_trip_com_url(hotel, checkin, checkout)
    if platform == Platform.AGODA:
        return build_agoda_url(hotel, checkin, checkout)
    if platform == Platform.GOOGLE_HOTELS:
        return build_google_hotels_booking_url(hotel, checkin, checkout)
    raise ValueError(f"Unsupported platform: {platform}")
