import asyncio
import time
from collections import OrderedDict
from datetime import date, datetime, timedelta, timezone
from typing import List, Optional, Sequence, Tuple

try:
    from zoneinfo import ZoneInfo, ZoneInfoNotFoundError
except ImportError:  # pragma: no cover
    ZoneInfo = None  # type: ignore[assignment]
    ZoneInfoNotFoundError = Exception  # type: ignore[assignment]

from app.adapters.base import BaseOTAAdapter
from app.adapters.booking_links import build_booking_url
from app.adapters.live_ota import CtripAdapter, FliggyAdapter, MeituanAdapter
from app.matcher import group_and_compare, normalize_room_quote
from app.models import (
    HotelBase,
    HotelCompareResponse,
    Platform,
    PlatformFetchResult,
    PlatformStatus,
    RawRoomQuote,
)

# 内存有界 LRU + TTL 缓存，默认缓存 15 分钟
CACHE_TTL_SECONDS = 900
MAX_CACHE_ENTRIES = 500
ADAPTER_TIMEOUT_SECONDS = 6.0

_COMPARE_CACHE: "OrderedDict[str, Tuple[float, HotelCompareResponse]]" = OrderedDict()

ADAPTERS: List[BaseOTAAdapter] = [
    CtripAdapter(),
    MeituanAdapter(),
    FliggyAdapter(),
]

_PLATFORM_LABELS = {
    Platform.CTRIP: "携程",
    Platform.MEITUAN: "美团",
    Platform.FLIGGY: "飞猪",
}

_PLATFORM_SOURCES = {
    Platform.CTRIP: "hotels.ctrip.com",
    Platform.MEITUAN: "ihotel.meituan.com",
    Platform.FLIGGY: "hotel.fliggy.com",
}

_CACHEABLE_STATUSES = {
    PlatformStatus.LIVE,
    PlatformStatus.NO_ROOM,
    PlatformStatus.RATE_LIMITED,
    PlatformStatus.AUTH_REQUIRED,
}


class DateValidationError(ValueError):
    """入离日期参数校验错误，映射为 HTTP 400。"""


def beijing_today() -> date:
    """获取北京时间（Asia/Shanghai / UTC+8）今日日期。"""
    if ZoneInfo is not None:
        try:
            return datetime.now(ZoneInfo("Asia/Shanghai")).date()
        except ZoneInfoNotFoundError:
            pass
    return datetime.now(timezone(timedelta(hours=8))).date()


def _now_beijing_iso() -> str:
    if ZoneInfo is not None:
        try:
            return datetime.now(ZoneInfo("Asia/Shanghai")).isoformat(timespec="seconds")
        except ZoneInfoNotFoundError:
            pass
    return datetime.now(timezone(timedelta(hours=8))).isoformat(timespec="seconds")


def validate_dates(checkin: str, checkout: str) -> Tuple[date, date, int]:
    """校验入离日期格式与范围，返回 (checkin_date, checkout_date, nights)。"""
    try:
        ci_date = datetime.strptime(checkin, "%Y-%m-%d").date()
        co_date = datetime.strptime(checkout, "%Y-%m-%d").date()
    except (ValueError, TypeError) as exc:
        raise DateValidationError("日期格式无效，请使用 YYYY-MM-DD 格式") from exc

    today = beijing_today()
    if ci_date < today:
        raise DateValidationError("入住日期不能早于今天")
    if co_date <= ci_date:
        raise DateValidationError("离店日期必须晚于入住日期")
    nights = (co_date - ci_date).days
    if nights > 30:
        raise DateValidationError("单次比价最多支持连续入住 30 晚")
    return ci_date, co_date, nights


def _calc_nights(checkin: str, checkout: str) -> int:
    d1 = datetime.strptime(checkin, "%Y-%m-%d")
    d2 = datetime.strptime(checkout, "%Y-%m-%d")
    return max(1, (d2 - d1).days)


def clear_compare_cache() -> None:
    """清空内存比价缓存。"""
    _COMPARE_CACHE.clear()


def _fallback_platform_result(
    platform: Platform,
    hotel: HotelBase,
    checkin: str,
    checkout: str,
    status: PlatformStatus,
    message: str,
    latency_ms: int,
    fetched_at: str,
) -> PlatformFetchResult:
    return PlatformFetchResult(
        platform=platform,
        platform_label=_PLATFORM_LABELS.get(platform, platform.value),
        status=status,
        status_message=message,
        source=_PLATFORM_SOURCES.get(platform, ""),
        booking_url=build_booking_url(platform, hotel, checkin, checkout),
        quote_count=0,
        lowest_price=None,
        latency_ms=latency_ms,
        fetched_at=fetched_at,
        is_live=False,
    )


async def _run_adapter_with_timeout(
    adapter: BaseOTAAdapter,
    hotel: HotelBase,
    checkin: str,
    checkout: str,
    timeout_seconds: float,
) -> Tuple[List[RawRoomQuote], PlatformFetchResult]:
    started = time.perf_counter()
    fetched_at = _now_beijing_iso()
    label = _PLATFORM_LABELS.get(adapter.platform, adapter.platform.value)
    try:
        return await asyncio.wait_for(
            adapter.fetch_result(hotel, checkin, checkout),
            timeout=timeout_seconds,
        )
    except asyncio.TimeoutError:
        latency_ms = int((time.perf_counter() - started) * 1000)
        return [], _fallback_platform_result(
            adapter.platform,
            hotel,
            checkin,
            checkout,
            PlatformStatus.TIMEOUT,
            f"{label}请求超时（>{timeout_seconds:.0f}s），请点击「去预订」前往官方页面核价",
            latency_ms,
            fetched_at,
        )
    except Exception as exc:
        latency_ms = int((time.perf_counter() - started) * 1000)
        return [], _fallback_platform_result(
            adapter.platform,
            hotel,
            checkin,
            checkout,
            PlatformStatus.ERROR,
            f"{label}采集异常（{type(exc).__name__}），请点击「去预订」核价",
            latency_ms,
            fetched_at,
        )


async def compare_hotel_prices(
    hotel: HotelBase,
    checkin: str,
    checkout: str,
    force_refresh: bool = False,
    adapters: Optional[Sequence[BaseOTAAdapter]] = None,
) -> HotelCompareResponse:
    _, _, nights = validate_dates(checkin, checkout)
    cache_key = f"{hotel.id}:{checkin}:{checkout}"
    now = time.time()

    if not force_refresh and cache_key in _COMPARE_CACHE:
        ts, cached_resp = _COMPARE_CACHE[cache_key]
        age = now - ts
        if age < CACHE_TTL_SECONDS:
            _COMPARE_CACHE.move_to_end(cache_key)
            return cached_resp.model_copy(
                deep=True,
                update={
                    "cache_hit": True,
                    "cache_expires_in_seconds": max(0, int(CACHE_TTL_SECONDS - age)),
                },
            )
        del _COMPARE_CACHE[cache_key]

    active_adapters = list(adapters) if adapters is not None else list(ADAPTERS)
    results = await asyncio.gather(
        *(
            _run_adapter_with_timeout(adapter, hotel, checkin, checkout, ADAPTER_TIMEOUT_SECONDS)
            for adapter in active_adapters
        ),
        return_exceptions=True,
    )

    raw_quotes: List[RawRoomQuote] = []
    platform_statuses: List[PlatformFetchResult] = []
    fetched_at = _now_beijing_iso()

    for adapter, res in zip(active_adapters, results):
        if isinstance(res, BaseException):
            platform_statuses.append(
                _fallback_platform_result(
                    adapter.platform,
                    hotel,
                    checkin,
                    checkout,
                    PlatformStatus.ERROR,
                    f"{_PLATFORM_LABELS.get(adapter.platform, adapter.platform.value)}采集失败，请点击「去预订」核价",
                    0,
                    fetched_at,
                )
            )
            continue
        quotes, status_res = res
        raw_quotes.extend(quotes)
        platform_statuses.append(status_res)

    normalized = [normalize_room_quote(q) for q in raw_quotes]
    groups = group_and_compare(normalized)

    has_live_quotes = any(len(g.quotes) > 0 for g in groups)
    partial_failure = any(s.status != PlatformStatus.LIVE for s in platform_statuses)
    cacheable = any(s.status in _CACHEABLE_STATUSES for s in platform_statuses)

    resp = HotelCompareResponse(
        hotel=hotel,
        checkin=checkin,
        checkout=checkout,
        nights=nights,
        cache_hit=False,
        groups=groups,
        fetched_at=fetched_at,
        cache_expires_in_seconds=CACHE_TTL_SECONDS if cacheable else 0,
        platform_statuses=platform_statuses,
        has_live_quotes=has_live_quotes,
        partial_failure=partial_failure,
    )

    if cacheable:
        _COMPARE_CACHE[cache_key] = (now, resp)
        _COMPARE_CACHE.move_to_end(cache_key)
        while len(_COMPARE_CACHE) > MAX_CACHE_ENTRIES:
            _COMPARE_CACHE.popitem(last=False)

    return resp
