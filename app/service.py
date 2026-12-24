import time
from collections import OrderedDict
from datetime import date, datetime, timedelta, timezone
from typing import List, Optional, Tuple

try:
    from zoneinfo import ZoneInfo, ZoneInfoNotFoundError
except ImportError:  # pragma: no cover
    ZoneInfo = None  # type: ignore[assignment]
    ZoneInfoNotFoundError = Exception  # type: ignore[assignment]

from app.adapters.google_hotels import (
    PLATFORM_LABELS,
    fetch_all_international_platforms,
)
from app.adapters.xotelo import (
    _is_xotelo_key,
    fetch_xotelo_platform_prices,
)
from app.database import save_price_snapshot
from app.matcher import group_and_compare, normalize_room_quote
from app.models import (
    HotelBase,
    HotelCompareResponse,
    PlatformStatus,
)

# 内存有界 LRU + TTL 缓存，默认缓存 15 分钟
CACHE_TTL_SECONDS = 900
MAX_CACHE_ENTRIES = 500
_COMPARE_CACHE: "OrderedDict[str, Tuple[float, HotelCompareResponse]]" = OrderedDict()

_CACHEABLE_STATUSES = {
    PlatformStatus.LIVE,
    PlatformStatus.NO_ROOM,
    PlatformStatus.RATE_LIMITED,
    PlatformStatus.AUTH_REQUIRED,
}


class DateValidationError(ValueError):
    """入住/离店日期非法时抛出。"""


def _beijing_tz():
    if ZoneInfo is not None:
        try:
            return ZoneInfo("Asia/Shanghai")
        except ZoneInfoNotFoundError:
            pass
    return timezone(timedelta(hours=8))


def beijing_today() -> date:
    return datetime.now(_beijing_tz()).date()


def _now_beijing_iso() -> str:
    return datetime.now(_beijing_tz()).isoformat(timespec="seconds")


def validate_dates(checkin: str, checkout: str) -> Tuple[date, date, int]:
    try:
        d1 = datetime.strptime(checkin, "%Y-%m-%d").date()
        d2 = datetime.strptime(checkout, "%Y-%m-%d").date()
    except (ValueError, TypeError) as exc:
        raise DateValidationError("日期格式无效，请使用 YYYY-MM-DD 格式") from exc

    today = beijing_today()
    if d1 < today:
        raise DateValidationError(f"入住日期不能早于今天（{today.isoformat()}）")
    if d2 <= d1:
        raise DateValidationError("离店日期必须晚于入住日期")
    nights = (d2 - d1).days
    if nights > 30:
        raise DateValidationError("单次比价最多支持连续入住 30 晚")
    return d1, d2, nights


def clear_compare_cache() -> None:
    _COMPARE_CACHE.clear()


async def compare_hotel_prices(
    hotel: HotelBase,
    checkin: str,
    checkout: str,
    force_refresh: bool = False,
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

    fetched_at = _now_beijing_iso()
    if _is_xotelo_key(hotel.ctrip_id):
        raw_quotes, platform_statuses = await fetch_xotelo_platform_prices(hotel, checkin, checkout)
    else:
        raw_quotes, platform_statuses = await fetch_all_international_platforms(hotel, checkin, checkout)

    normalized = [normalize_room_quote(q) for q in raw_quotes]
    groups = group_and_compare(normalized)

    has_live_quotes = any(len(g.quotes) > 0 for g in groups)
    partial_failure = any(s.status != PlatformStatus.LIVE for s in platform_statuses)
    cacheable = any(s.status in _CACHEABLE_STATUSES for s in platform_statuses)

    # 计算跨渠道 Rate Parity（价格一致性）诊断指标
    live_prices = [q.price for g in groups for q in g.quotes]
    parity_status = "no_data"
    parity_label = "暂无多渠道报价"
    parity_label_en = "Single or no live quote"
    disparity_amount = 0.0
    disparity_pct = 0.0
    if len(live_prices) >= 2:
        p_min = min(live_prices)
        p_max = max(live_prices)
        disparity_amount = round(p_max - p_min, 2)
        disparity_pct = round((disparity_amount / p_max) * 100.0, 1) if p_max > 0 else 0.0
        if disparity_pct < 2.0:
            parity_status = "parity"
            parity_label = "渠道价格基本一致（Parity Maintained）"
            parity_label_en = "Rate Parity Maintained"
        elif disparity_pct < 8.0:
            parity_status = "minor_disparity"
            parity_label = f"轻度价差（{disparity_pct:.1f}%）"
            parity_label_en = f"Minor Disparity ({disparity_pct:.1f}%)"
        else:
            parity_status = "undercutting"
            parity_label = f"存在明显破价（Rate Undercutting · {disparity_pct:.1f}%）"
            parity_label_en = f"Rate Undercutting Detected ({disparity_pct:.1f}%)"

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
        parity_status=parity_status,
        parity_label=parity_label,
        parity_label_en=parity_label_en,
        disparity_amount=disparity_amount,
        disparity_pct=disparity_pct,
    )

    if has_live_quotes and groups:
        try:
            best_group = groups[0]
            save_price_snapshot(
                hotel.id,
                best_group.lowest_price,
                source=PLATFORM_LABELS.get(best_group.lowest_platform, "实时报价"),
                checkin=checkin,
                checkout=checkout,
            )
        except Exception:
            pass

    if cacheable:
        _COMPARE_CACHE[cache_key] = (now, resp)
        _COMPARE_CACHE.move_to_end(cache_key)
        while len(_COMPARE_CACHE) > MAX_CACHE_ENTRIES:
            _COMPARE_CACHE.popitem(last=False)

    return resp
