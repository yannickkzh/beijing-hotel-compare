"""
Xotelo 免费免 Key / 免手机验证实时国际酒店比价适配器（数据源：TripAdvisor / data.xotelo.com）。
实测北京（location_key=g294212）覆盖 10,000 家酒店，一次请求直接返回：
  - Booking.com
  - Trip.com（携程海外版）
  - Agoda.com
  - 其他国际渠道（Expedia / Hotels.com / StayForLong / Prestigia 等，归入 Google Hotels 聚合展示）
"""
import time
from datetime import datetime, timedelta, timezone
from typing import Dict, List, Optional, Tuple
import httpx

from app.adapters.booking_links import build_booking_url, build_tripadvisor_detail_url
from app.models import (
    HotelBase,
    Platform,
    PlatformFetchResult,
    PlatformStatus,
    RawRoomQuote,
)

_CST = timezone(timedelta(hours=8))

BEIJING_LOCATION_KEY = "g294212"
XOTELO_BASE = "https://data.xotelo.com/api"

PLATFORM_LABELS: Dict[Platform, str] = {
    Platform.BOOKING: "Booking.com",
    Platform.TRIP_COM: "Trip.com",
    Platform.AGODA: "Agoda",
    Platform.GOOGLE_HOTELS: "TripAdvisor聚合",
}

PLATFORM_SOURCES: Dict[Platform, str] = {
    Platform.BOOKING: "booking.com",
    Platform.TRIP_COM: "trip.com",
    Platform.AGODA: "agoda.com",
    Platform.GOOGLE_HOTELS: "tripadvisor.com",
}

ORDERED_PLATFORMS: List[Platform] = [
    Platform.BOOKING,
    Platform.TRIP_COM,
    Platform.AGODA,
    Platform.GOOGLE_HOTELS,
]


def _now_iso() -> str:
    return datetime.now(_CST).isoformat(timespec="seconds")


def _classify_vendor(code: str, name: str) -> Platform:
    text = f"{code} {name}".lower()
    if "booking" in text:
        return Platform.BOOKING
    if "ctrip" in text or "trip.com" in text or "携程" in text:
        return Platform.TRIP_COM
    if "agoda" in text:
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
) -> PlatformFetchResult:
    q_list = quotes or []
    lowest = min((q.price for q in q_list), default=None)
    return PlatformFetchResult(
        platform=platform,
        platform_label=PLATFORM_LABELS[platform],
        status=status,
        status_message=message,
        source=PLATFORM_SOURCES[platform],
        booking_url=build_booking_url(platform, hotel, checkin, checkout),
        quote_count=len(q_list),
        lowest_price=lowest,
        latency_ms=latency_ms,
        fetched_at=fetched_at,
        is_live=status == PlatformStatus.LIVE and len(q_list) > 0,
    )


def _is_xotelo_key(raw: Optional[str]) -> bool:
    return bool(raw and raw.startswith("g") and "-d" in raw)


async def fetch_xotelo_platform_prices(
    hotel: HotelBase,
    checkin: str,
    checkout: str,
    hotel_key: Optional[str] = None,
    transport: Optional[httpx.AsyncBaseTransport] = None,
) -> Tuple[List[RawRoomQuote], List[PlatformFetchResult]]:
    """
    通过 Xotelo 免费 API 拉取真实 Booking.com / Trip.com / Agoda 等实时人民币报价。
    优先使用传入的 hotel_key 或 hotel.ctrip_id 中存储的 Xotelo key（格式 g294212-dXXXXXX）。
    """
    started = time.perf_counter()
    fetched_at = _now_iso()

    resolved_key = hotel_key if _is_xotelo_key(hotel_key) else (
        hotel.ctrip_id if _is_xotelo_key(hotel.ctrip_id) else None
    )

    if not resolved_key:
        statuses = [
            _make_status(
                p, hotel, checkin, checkout,
                PlatformStatus.NO_ROOM,
                "该门店暂未绑定国际比价 ID，可点击下方链接直达官网核价",
                0, fetched_at,
            )
            for p in ORDERED_PLATFORMS
        ]
        return [], statuses

    try:
        async with httpx.AsyncClient(timeout=12.0, transport=transport) as client:
            resp = await client.get(
                f"{XOTELO_BASE}/rates",
                params={
                    "hotel_key": resolved_key,
                    "chk_in": checkin,
                    "chk_out": checkout,
                    "currency": "CNY",
                    "rooms": 1,
                    "adults": 2,
                },
            )
            latency_ms = int((time.perf_counter() - started) * 1000)

            if resp.status_code != 200:
                msg = f"实时报价源返回异常（HTTP {resp.status_code}），请点击链接核价"
                return [], [
                    _make_status(p, hotel, checkin, checkout, PlatformStatus.ERROR, msg, latency_ms, fetched_at)
                    for p in ORDERED_PLATFORMS
                ]
            data = resp.json()
    except httpx.TimeoutException:
        latency_ms = int((time.perf_counter() - started) * 1000)
        msg = "实时报价源超时（>12s），请稍后重试或点击链接核价"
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

    rates = ((data.get("result") or {}).get("rates")) or []
    buckets: Dict[Platform, List[RawRoomQuote]] = {p: [] for p in ORDERED_PLATFORMS}
    all_quotes: List[RawRoomQuote] = []

    for item in rates:
        rate_val = item.get("rate")
        if not isinstance(rate_val, (int, float)) or rate_val <= 0:
            continue
        tax_val = item.get("tax")
        has_tax = isinstance(tax_val, (int, float)) and tax_val > 0
        total_price = round(float(rate_val) + (float(tax_val) if has_tax else 0.0), 2)
        tax_label = f"含税 ¥{total_price:.0f}" if has_tax else "基准价(税费另计)"
        code = str(item.get("code") or "")
        vendor = str(item.get("name") or code or "OTA")
        platform = _classify_vendor(code, vendor)
        # 第三方渠道（ZenHotels/Vio/StayForLong 等）直接精确跳转至该酒店的官方 TripAdvisor 详情页，绝不跳去错位搜索页
        if platform == Platform.GOOGLE_HOTELS:
            link = build_tripadvisor_detail_url(resolved_key) or build_booking_url(platform, hotel, checkin, checkout)
        else:
            link = build_booking_url(platform, hotel, checkin, checkout)
        q = RawRoomQuote(
            platform=platform,
            hotel_id=hotel.id,
            raw_room_name=f"{vendor} 标准房 ({tax_label})",
            price=total_price,
            deep_link=link,
            source=vendor,
            fetched_at=fetched_at,
        )
        buckets[platform].append(q)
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
                    f"实时报价已获取（最低 ¥{lowest:.0f}/晚）",
                    latency_ms, fetched_at,
                    quotes=p_quotes,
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
