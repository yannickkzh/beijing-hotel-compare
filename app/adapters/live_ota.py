import json
import math
import os
import re
import time
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, Iterable, List, Optional, Tuple
from urllib.parse import quote

import httpx

from app.adapters.base import BaseOTAAdapter
from app.adapters.booking_links import build_booking_url, is_real_platform_id
from app.matcher import is_same_hotel, name_similarity
from app.models import (
    HotelBase,
    Platform,
    PlatformFetchResult,
    PlatformStatus,
    RawRoomQuote,
)

_BEIJING_TZ = timezone(timedelta(hours=8))

_DEFAULT_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/131.0.0.0 Safari/537.36"
    ),
    "Accept": "text/html,application/xhtml+xml,application/json;q=0.9,*/*;q=0.8",
    "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
}

_RATE_LIMIT_MARKERS = (
    "operation forbidden",
    "spiderindefence",
    "verify.meituan.com",
    "captcha",
    "x5sec",
    "验证码",
    "访问受限",
    "请求过于频繁",
    "anti_spider",
)

_AUTH_MARKERS = (
    "passport.ctrip.com",
    "login.taobao.com",
    "passport.meituan.com",
    "账号登录",
    "<title>登录",
    "<title>登录首页",
)

_PLATFORM_LABELS = {
    Platform.CTRIP: "携程",
    Platform.MEITUAN: "美团",
    Platform.FLIGGY: "飞猪",
}


def _now_iso() -> str:
    return datetime.now(_BEIJING_TZ).isoformat(timespec="seconds")


def _extract_balanced_json(text: str, start_idx: int) -> Optional[Any]:
    """从指定位置起解析第一个完整 JSON 对象。"""
    brace_start = text.find("{", start_idx)
    if brace_start < 0:
        return None
    depth = 0
    in_str = False
    escape = False
    for idx in range(brace_start, len(text)):
        ch = text[idx]
        if in_str:
            if escape:
                escape = False
            elif ch == "\\":
                escape = True
            elif ch == '"':
                in_str = False
            continue
        if ch == '"':
            in_str = True
        elif ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0:
                snippet = text[brace_start : idx + 1]
                try:
                    return json.loads(snippet)
                except json.JSONDecodeError:
                    return None
    return None


def _extract_embedded_json_objects(html: str, markers: Tuple[str, ...]) -> List[Dict[str, Any]]:
    results: List[Dict[str, Any]] = []
    for marker in markers:
        for m in re.finditer(re.escape(marker), html):
            parsed = _extract_balanced_json(html, m.end())
            if isinstance(parsed, dict):
                results.append(parsed)
    next_match = re.search(
        r'<script[^>]*id=["\']__NEXT_DATA__["\'][^>]*>(.*?)</script>',
        html,
        re.DOTALL | re.IGNORECASE,
    )
    if next_match:
        try:
            parsed = json.loads(next_match.group(1).strip())
            if isinstance(parsed, dict):
                results.append(parsed)
        except json.JSONDecodeError:
            pass
    return results


def _safe_float(val: Any) -> Optional[float]:
    if val is None or isinstance(val, bool):
        return None
    try:
        num = float(str(val).replace("¥", "").replace(",", "").strip())
        if math.isfinite(num) and num > 0:
            return num
    except (ValueError, TypeError):
        return None
    return None


def _safe_coord(
    val: Any, min_val: float = -180.0, max_val: float = 180.0
) -> Optional[float]:
    if val is None or isinstance(val, bool):
        return None
    try:
        num = float(val)
        if math.isfinite(num) and num != 0.0 and min_val <= num <= max_val:
            return num
    except (ValueError, TypeError):
        return None
    return None


def _hotel_matches_candidate(target: HotelBase, cand: Dict[str, Any]) -> bool:
    cand_name = (
        cand.get("hotelName")
        or cand.get("name")
        or cand.get("poiName")
        or cand.get("title")
        or ""
    )
    if not isinstance(cand_name, str) or not cand_name.strip():
        return False

    cand_lat = _safe_coord(cand.get("latitude") or cand.get("lat"), -90.0, 90.0)
    cand_lon = _safe_coord(
        cand.get("longitude") or cand.get("lng") or cand.get("lon"), -180.0, 180.0
    )
    if cand_lat is not None and cand_lon is not None:
        return is_same_hotel(
            target.name,
            target.latitude,
            target.longitude,
            cand_name,
            cand_lat,
            cand_lon,
        )
    sim = name_similarity(target.name, cand_name)
    return sim >= 0.65


def _extract_rooms_from_item(
    item: Dict[str, Any],
    platform: Platform,
    hotel: HotelBase,
    booking_url: str,
    source: str,
    fetched_at: str,
) -> List[RawRoomQuote]:
    room_lists: List[Any] = []
    for key in ("rooms", "roomList", "roomInfos", "goods", "roomPlans"):
        val = item.get(key)
        if isinstance(val, list):
            room_lists.append(val)

    quotes: List[RawRoomQuote] = []
    for rlist in room_lists:
        for room in rlist:
            if not isinstance(room, dict):
                continue
            room_name = (
                room.get("raw_room_name")
                or room.get("roomName")
                or room.get("name")
                or room.get("title")
                or ""
            )
            if not isinstance(room_name, str) or not room_name.strip():
                continue
            price = _safe_float(
                room.get("price")
                or room.get("salePrice")
                or room.get("lowestPrice")
                or room.get("displayPrice")
            )
            if price is None or price <= 0:
                continue
            orig = _safe_float(
                room.get("original_price")
                or room.get("originalPrice")
                or room.get("marketPrice")
            )
            is_member = bool(
                room.get("is_member_only")
                or room.get("isMemberOnly")
                or room.get("memberOnly")
                or False
            )
            member_tag = room.get("member_tag") or room.get("memberTag") or room.get("vipTag")
            quotes.append(
                RawRoomQuote(
                    platform=platform,
                    hotel_id=hotel.id,
                    raw_room_name=room_name.strip(),
                    price=round(price, 2),
                    original_price=round(orig, 2) if orig and orig > price else None,
                    is_member_only=is_member,
                    member_tag=str(member_tag) if member_tag else None,
                    deep_link=booking_url,
                    source=source,
                    fetched_at=fetched_at,
                )
            )
    return quotes


def _collect_candidate_hotel_dicts(payload: Any) -> List[Dict[str, Any]]:
    """递归从平台 JSON 响应中提取候选酒店列表。"""
    candidates: List[Dict[str, Any]] = []
    if isinstance(payload, dict):
        for key in ("hotelList", "hotels", "searchresult", "searchResult", "poiList", "list"):
            val = payload.get(key)
            if isinstance(val, list):
                for entry in val:
                    if isinstance(entry, dict):
                        candidates.append(entry)
        # 如果当前 dict 直接代表单家酒店且包含房间列表
        if any(k in payload for k in ("rooms", "roomList", "roomInfos", "goods", "roomPlans")):
            candidates.append(payload)
        for k, v in payload.items():
            if k not in ("hotelList", "hotels", "searchresult", "searchResult", "poiList", "list", "rooms", "roomList", "roomInfos", "goods", "roomPlans"):
                if isinstance(v, (dict, list)):
                    candidates.extend(_collect_candidate_hotel_dicts(v))
    elif isinstance(payload, list):
        for item in payload:
            if isinstance(item, dict):
                candidates.extend(_collect_candidate_hotel_dicts(item))
    return candidates


def _detect_gate_status(resp: httpx.Response) -> Optional[Tuple[PlatformStatus, str]]:
    final_url = str(resp.url).lower()
    location = resp.headers.get("location", "").lower()
    body_lower = resp.text.lower()
    combined = f"{final_url}\n{location}\n{body_lower[:12000]}"

    if any(m in combined for m in _AUTH_MARKERS):
        return (
            PlatformStatus.AUTH_REQUIRED,
            "平台触发登录校验，无法匿名直采实时房态，请点击「去预订」前往官方页面核价",
        )
    if resp.status_code in (403, 429) or any(m in combined for m in _RATE_LIMIT_MARKERS):
        return (
            PlatformStatus.RATE_LIMITED,
            "触发平台反爬风控或频率限制，暂未返回实时报价，请点击「去预订」前往官方页面核价",
        )
    return None


class _BaseLiveOTAAdapter(BaseOTAAdapter):
    source: str
    cookie_env_var: str

    def __init__(
        self,
        transport: Optional[httpx.AsyncBaseTransport] = None,
        timeout: float = 5.0,
    ) -> None:
        self._transport = transport
        self._timeout = timeout

    def _build_url(self, hotel: HotelBase, checkin: str, checkout: str) -> str:
        raise NotImplementedError

    def _extract_payloads(self, resp: httpx.Response) -> Tuple[List[Dict[str, Any]], bool]:
        raise NotImplementedError

    def _build_headers(self) -> Dict[str, str]:
        headers = dict(_DEFAULT_HEADERS)
        cookie = os.getenv(self.cookie_env_var, "").strip()
        if cookie:
            headers["Cookie"] = cookie
        return headers

    def _make_result(
        self,
        hotel: HotelBase,
        checkin: str,
        checkout: str,
        status: PlatformStatus,
        status_message: str,
        quotes: List[RawRoomQuote],
        latency_ms: int,
        fetched_at: str,
    ) -> Tuple[List[RawRoomQuote], PlatformFetchResult]:
        booking_url = build_booking_url(self.platform, hotel, checkin, checkout)
        lowest_price = min((q.price for q in quotes), default=None)
        is_live = status == PlatformStatus.LIVE and len(quotes) > 0
        return quotes, PlatformFetchResult(
            platform=self.platform,
            platform_label=_PLATFORM_LABELS[self.platform],
            status=status,
            status_message=status_message,
            source=self.source,
            booking_url=booking_url,
            quote_count=len(quotes),
            lowest_price=lowest_price,
            latency_ms=latency_ms,
            fetched_at=fetched_at,
            is_live=is_live,
        )

    async def fetch_result(
        self,
        hotel: HotelBase,
        checkin: str,
        checkout: str,
        client: Optional[httpx.AsyncClient] = None,
    ) -> Tuple[List[RawRoomQuote], PlatformFetchResult]:
        started = time.perf_counter()
        fetched_at = _now_iso()
        booking_url = build_booking_url(self.platform, hotel, checkin, checkout)
        probe_url = self._build_url(hotel, checkin, checkout)
        headers = self._build_headers()

        try:
            if client is not None:
                resp = await client.get(probe_url, headers=headers, follow_redirects=True)
            else:
                async with httpx.AsyncClient(
                    transport=self._transport,
                    timeout=self._timeout,
                    follow_redirects=True,
                ) as owned_client:
                    resp = await owned_client.get(probe_url, headers=headers)
        except httpx.TimeoutException:
            latency_ms = int((time.perf_counter() - started) * 1000)
            return self._make_result(
                hotel,
                checkin,
                checkout,
                PlatformStatus.TIMEOUT,
                f"{_PLATFORM_LABELS[self.platform]}请求超时，请点击「去预订」前往官方页面核价",
                [],
                latency_ms,
                fetched_at,
            )
        except httpx.HTTPError as exc:
            latency_ms = int((time.perf_counter() - started) * 1000)
            return self._make_result(
                hotel,
                checkin,
                checkout,
                PlatformStatus.ERROR,
                f"{_PLATFORM_LABELS[self.platform]}网络请求异常（{type(exc).__name__}），请点击「去预订」核价",
                [],
                latency_ms,
                fetched_at,
            )

        latency_ms = int((time.perf_counter() - started) * 1000)

        gate = _detect_gate_status(resp)
        if gate is not None:
            gate_status, gate_msg = gate
            return self._make_result(
                hotel, checkin, checkout, gate_status, gate_msg, [], latency_ms, fetched_at
            )

        if resp.status_code >= 400:
            return self._make_result(
                hotel,
                checkin,
                checkout,
                PlatformStatus.ERROR,
                f"{_PLATFORM_LABELS[self.platform]}返回异常状态码 HTTP {resp.status_code}，请点击「去预订」核价",
                [],
                latency_ms,
                fetched_at,
            )

        payloads, is_ssr_shell = self._extract_payloads(resp)
        if not payloads:
            if is_ssr_shell:
                return self._make_result(
                    hotel,
                    checkin,
                    checkout,
                    PlatformStatus.AUTH_REQUIRED,
                    f"{_PLATFORM_LABELS[self.platform]}未返回实时房态库存（需登录态或客户端校验），请点击「去预订」核价",
                    [],
                    latency_ms,
                    fetched_at,
                )
            return self._make_result(
                hotel,
                checkin,
                checkout,
                PlatformStatus.ERROR,
                f"{_PLATFORM_LABELS[self.platform]}未解析到结构化报价数据，请点击「去预订」核价",
                [],
                latency_ms,
                fetched_at,
            )

        candidates: List[Dict[str, Any]] = []
        for p in payloads:
            candidates.extend(_collect_candidate_hotel_dicts(p))

        if not candidates:
            if is_ssr_shell:
                return self._make_result(
                    hotel,
                    checkin,
                    checkout,
                    PlatformStatus.AUTH_REQUIRED,
                    f"{_PLATFORM_LABELS[self.platform]}返回静态页面壳（未包含房型库存），请点击「去预订」核价",
                    [],
                    latency_ms,
                    fetched_at,
                )
            return self._make_result(
                hotel,
                checkin,
                checkout,
                PlatformStatus.NO_ROOM,
                f"{_PLATFORM_LABELS[self.platform]}当前日期未检索到可订房型",
                [],
                latency_ms,
                fetched_at,
            )

        matched_quotes: List[RawRoomQuote] = []
        matched_any_hotel = False
        for cand in candidates:
            has_name = any(
                isinstance(cand.get(k), str) and cand.get(k).strip()
                for k in ("hotelName", "name", "poiName", "title")
            )
            if has_name:
                if not _hotel_matches_candidate(hotel, cand):
                    continue
                matched_any_hotel = True
            elif len(candidates) == 1:
                matched_any_hotel = True
            else:
                continue

            matched_quotes.extend(
                _extract_rooms_from_item(
                    cand,
                    platform=self.platform,
                    hotel=hotel,
                    booking_url=booking_url,
                    source=self.source,
                    fetched_at=fetched_at,
                )
            )

        if matched_quotes:
            return self._make_result(
                hotel,
                checkin,
                checkout,
                PlatformStatus.LIVE,
                f"已获取 {_PLATFORM_LABELS[self.platform]} 实时报价（共 {len(matched_quotes)} 个房型）",
                matched_quotes,
                latency_ms,
                fetched_at,
            )

        if matched_any_hotel:
            return self._make_result(
                hotel,
                checkin,
                checkout,
                PlatformStatus.NO_ROOM,
                f"{_PLATFORM_LABELS[self.platform]}已匹配该酒店，但当前入住日期暂无可订房型或已售罄",
                [],
                latency_ms,
                fetched_at,
            )

        return self._make_result(
            hotel,
            checkin,
            checkout,
            PlatformStatus.NO_ROOM,
            f"{_PLATFORM_LABELS[self.platform]}未匹配到同名同址酒店的实时房型",
            [],
            latency_ms,
            fetched_at,
        )


class CtripAdapter(_BaseLiveOTAAdapter):
    platform = Platform.CTRIP
    source = "hotels.ctrip.com"
    cookie_env_var = "CTRIP_COOKIE"

    def _build_url(self, hotel: HotelBase, checkin: str, checkout: str) -> str:
        ci = quote(checkin, safe="-")
        co = quote(checkout, safe="-")
        if is_real_platform_id(hotel.ctrip_id):
            return f"https://hotels.ctrip.com/hotels/{hotel.ctrip_id}.html?checkin={ci}&checkout={co}"
        kw = quote(hotel.name, safe="")
        return (
            "https://hotels.ctrip.com/hotels/list"
            f"?city=1&cityId=1&countryId=1&checkin={ci}&checkout={co}&keyword={kw}"
        )

    def _extract_payloads(self, resp: httpx.Response) -> Tuple[List[Dict[str, Any]], bool]:
        ctype = resp.headers.get("content-type", "").lower()
        if "application/json" in ctype or resp.text.lstrip().startswith("{"):
            try:
                data = resp.json()
                if isinstance(data, dict):
                    return [data], False
            except ValueError:
                pass
        objs = _extract_embedded_json_objects(
            resp.text, ("window.__NFES_DATA__", "window.__INITIAL_STATE__")
        )
        is_ssr = "window.__nfes_data__" in resp.text.lower()
        return objs, is_ssr


class MeituanAdapter(_BaseLiveOTAAdapter):
    platform = Platform.MEITUAN
    source = "ihotel.meituan.com"
    cookie_env_var = "MEITUAN_COOKIE"

    def _build_url(self, hotel: HotelBase, checkin: str, checkout: str) -> str:
        ci_compact = quote(checkin.replace("-", ""), safe="")
        co_compact = quote(checkout.replace("-", ""), safe="")
        kw = quote(hotel.name, safe="")
        return (
            "https://ihotel.meituan.com/hbsearch/HotelSearch"
            f"?utm_medium=pc&version_name=999.9&cateId=20&attr_28=129&cityId=1"
            f"&offset=0&limit=5&startDay={ci_compact}&endDay={co_compact}&q={kw}"
        )

    def _extract_payloads(self, resp: httpx.Response) -> Tuple[List[Dict[str, Any]], bool]:
        try:
            data = resp.json()
            if isinstance(data, dict):
                return [data], False
        except ValueError:
            pass
        objs = _extract_embedded_json_objects(resp.text, ("window.__INITIAL_STATE__",))
        return objs, False


class FliggyAdapter(_BaseLiveOTAAdapter):
    platform = Platform.FLIGGY
    source = "hotel.fliggy.com"
    cookie_env_var = "FLIGGY_COOKIE"

    def _build_url(self, hotel: HotelBase, checkin: str, checkout: str) -> str:
        ci = quote(checkin, safe="-")
        co = quote(checkout, safe="-")
        kw = quote(hotel.name, safe="")
        return (
            "https://hotel.fliggy.com/hotel_list3.htm"
            f"?city=110100&cityName=%E5%8C%97%E4%BA%AC&checkIn={ci}&checkOut={co}"
            f"&keywords={kw}&_output_charset=utf8"
        )

    def _extract_payloads(self, resp: httpx.Response) -> Tuple[List[Dict[str, Any]], bool]:
        ctype = resp.headers.get("content-type", "").lower()
        if "application/json" in ctype or resp.text.lstrip().startswith("{"):
            try:
                data = resp.json()
                if isinstance(data, dict):
                    return [data], False
            except ValueError:
                pass
        objs = _extract_embedded_json_objects(
            resp.text, ("window.__INITIAL_STATE__", "window.g_config", "window.__NFES_DATA__")
        )
        is_ssr = "<html" in resp.text.lower()
        return objs, is_ssr
