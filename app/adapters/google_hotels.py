"""
Google Hotels（通过 SerpApi）国际多平台聚合实时比价适配器。
单次请求即可将返回的多渠道实时价格自动拆分归类至：
  - Booking.com
  - Trip.com（携程海外版）
  - Agoda
  - Google Hotels（聚合其他渠道如 Expedia / Hotels.com / 官网等）

配置方式：
  在环境变量中设置 SERPAPI_KEY（免费版约 250 次/月，https://serpapi.com/）：
    $env:SERPAPI_KEY="你的Key"
"""
import os
import time
from datetime import datetime, timedelta, timezone
from typing import Dict, List, Optional, Tuple
import httpx

from app.adapters.booking_links import build_booking_url
from app.models import (
    HotelBase,
    Platform,
    PlatformFetchResult,
    PlatformStatus,
    RawRoomQuote,
)

_CST = timezone(timedelta(hours=8))

PLATFORM_LABELS: Dict[Platform, str] = {
    Platform.BOOKING: "Booking.com",
    Platform.TRIP_COM: "Trip.com",
    Platform.AGODA: "Agoda",
    Platform.GOOGLE_HOTELS: "Google Hotels",
}

PLATFORM_SOURCES: Dict[Platform, str] = {
    Platform.BOOKING: "booking.com",
    Platform.TRIP_COM: "trip.com",
    Platform.AGODA: "agoda.com",
    Platform.GOOGLE_HOTELS: "google.com/travel/hotels",
}

ORDERED_PLATFORMS: List[Platform] = [
    Platform.BOOKING,
    Platform.TRIP_COM,
    Platform.AGODA,
    Platform.GOOGLE_HOTELS,
]


def _now_iso() -> str:
    return datetime.now(_CST).isoformat(timespec="seconds")


def _extract_price(rate_obj: object) -> Optional[float]:
    if not isinstance(rate_obj, dict):
        return None
    raw = rate_obj.get("extracted_lowest")
    if isinstance(raw, (int, float)) and raw > 0:
        return round(float(raw), 2)
    return None


def _classify_vendor(vendor_name: str) -> Platform:
    v = (vendor_name or "").lower()
    if "booking" in v:
        return Platform.BOOKING
    if "trip.com" in v or "ctrip" in v or "携程" in v:
        return Platform.TRIP_COM
    if "agoda" in v:
        return Platform.AGODA
    return Platform.GOOGLE_HOTELS


def _make_status(
    platform: Platform,
    hotel: HotelBase,
    checkin: str,
    checkout: str,
    status: PlatformStatus,
    message: str,
    latency_ms: int,
    fetched_at: str,
    quotes: Optional[List[RawRoomQuote]] = None,
    override_url: Optional[str] = None,
) -> PlatformFetchResult:
    q_list = quotes or []
    lowest = min((q.price for q in q_list), default=None)
    return PlatformFetchResult(
        platform=platform,
        platform_label=PLATFORM_LABELS[platform],
        status=status,
        status_message=message,
        source=PLATFORM_SOURCES[platform],
        booking_url=override_url or build_booking_url(platform, hotel, checkin, checkout),
        quote_count=len(q_list),
        lowest_price=lowest,
        latency_ms=latency_ms,
        fetched_at=fetched_at,
        is_live=status == PlatformStatus.LIVE and len(q_list) > 0,
    )


async def fetch_all_international_platforms(
    hotel: HotelBase,
    checkin: str,
    checkout: str,
    api_key: Optional[str] = None,
    transport: Optional[httpx.AsyncBaseTransport] = None,
) -> Tuple[List[RawRoomQuote], List[PlatformFetchResult]]:
    """一次 SerpApi 请求拆分为 Booking.com / Trip.com / Agoda / Google Hotels 4 平台结果。"""
    started = time.perf_counter()
    fetched_at = _now_iso()
    resolved_key = (api_key if api_key is not None else os.getenv("SERPAPI_KEY", "")).strip()

    if not resolved_key:
        statuses = [
            _make_status(
                p, hotel, checkin, checkout,
                PlatformStatus.AUTH_REQUIRED,
                "该门店暂未收录国际实时比价源，可直接点击下方按钮直达官网核价",
                0, fetched_at,
            )
            for p in ORDERED_PLATFORMS
        ]
        return [], statuses

    params = {
        "engine": "google_hotels",
        "q": f"{hotel.name} Beijing",
        "check_in_date": checkin,
        "check_out_date": checkout,
        "currency": "CNY",
        "hl": "zh-cn",
        "gl": "cn",
        "api_key": resolved_key,
    }

    try:
        async with httpx.AsyncClient(timeout=10.0, transport=transport) as client:
            resp = await client.get("https://serpapi.com/search.json", params=params)
            latency_ms = int((time.perf_counter() - started) * 1000)

            if resp.status_code == 429:
                msg = "SerpApi 免费额度或频率已达上限，请直接跳转官方页面核价"
                return [], [
                    _make_status(p, hotel, checkin, checkout, PlatformStatus.RATE_LIMITED, msg, latency_ms, fetched_at)
                    for p in ORDERED_PLATFORMS
                ]

            if resp.status_code != 200:
                msg = f"SerpApi 返回异常（HTTP {resp.status_code}），请点击链接核价"
                return [], [
                    _make_status(p, hotel, checkin, checkout, PlatformStatus.ERROR, msg, latency_ms, fetched_at)
                    for p in ORDERED_PLATFORMS
                ]

            data = resp.json()
    except httpx.TimeoutException:
        latency_ms = int((time.perf_counter() - started) * 1000)
        msg = "国际聚合适配器超时（>10s），请点击链接前往官方页面核价"
        return [], [
            _make_status(p, hotel, checkin, checkout, PlatformStatus.TIMEOUT, msg, latency_ms, fetched_at)
            for p in ORDERED_PLATFORMS
        ]
    except Exception as exc:
        latency_ms = int((time.perf_counter() - started) * 1000)
        msg = f"查询异常（{type(exc).__name__}），请点击链接核价"
        return [], [
            _make_status(p, hotel, checkin, checkout, PlatformStatus.ERROR, msg, latency_ms, fetched_at)
            for p in ORDERED_PLATFORMS
        ]

    # 按平台归类报价
    buckets: Dict[Platform, List[RawRoomQuote]] = {p: [] for p in ORDERED_PLATFORMS}
    all_quotes: List[RawRoomQuote] = []

    direct_prices = data.get("prices") or []
    for item in direct_prices:
        rate = _extract_price(item.get("rate_per_night"))
        if rate is None:
            continue
        vendor = item.get("source") or "Google Hotels"
        platform = _classify_vendor(vendor)
        link = item.get("link") or build_booking_url(platform, hotel, checkin, checkout)
        q = RawRoomQuote(
            platform=platform,
            hotel_id=hotel.id,
            raw_room_name=f"{vendor} 标准房(含税参考)",
            price=rate,
            deep_link=link,
            source=vendor,
            fetched_at=fetched_at,
        )
        buckets[platform].append(q)
        all_quotes.append(q)

    # 若未命中单店 prices，尝试从 properties 列表补充 Google Hotels 最低价
    if not all_quotes:
        props = data.get("properties") or []
        for prop in props[:3]:
            rate = _extract_price(prop.get("rate_per_night"))
            if rate is None:
                continue
            prop_name = prop.get("name") or hotel.name
            link = prop.get("link") or build_booking_url(Platform.GOOGLE_HOTELS, hotel, checkin, checkout)
            q = RawRoomQuote(
                platform=Platform.GOOGLE_HOTELS,
                hotel_id=hotel.id,
                raw_room_name=f"{prop_name} 标准房(聚合低价)",
                price=rate,
                deep_link=link,
                source="Google Hotels",
                fetched_at=fetched_at,
            )
            buckets[Platform.GOOGLE_HOTELS].append(q)
            all_quotes.append(q)

    statuses: List[PlatformFetchResult] = []
    for p in ORDERED_PLATFORMS:
        p_quotes = buckets[p]
        if p_quotes:
            lowest = min(q.price for q in p_quotes)
            statuses.append(
                _make_status(
                    p, hotel, checkin, checkout,
                    PlatformStatus.LIVE,
                    f"已获取实时报价（最低 ¥{lowest:.0f}/晚）",
                    latency_ms, fetched_at,
                    quotes=p_quotes,
                    override_url=p_quotes[0].deep_link,
                )
            )
        else:
            statuses.append(
                _make_status(
                    p, hotel, checkin, checkout,
                    PlatformStatus.NO_ROOM,
                    "当前日期未返回该渠道报价，可点击链接前往官网核查",
                    latency_ms, fetched_at,
                )
            )

    return all_quotes, statuses
