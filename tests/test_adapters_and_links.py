import asyncio
from datetime import timedelta
from urllib.parse import parse_qs, urlparse

import httpx
import pytest
from fastapi.testclient import TestClient

from app.adapters.booking_links import (
    build_booking_url,
    build_ctrip_booking_url,
    build_fliggy_booking_url,
    build_meituan_booking_url,
    is_real_platform_id,
)
from app.adapters.live_ota import CtripAdapter, FliggyAdapter, MeituanAdapter
from app.database import search_hotels_paged, suggest_hotels
from app.main import app
from app.models import HotelBase, Platform, PlatformStatus
from app.service import beijing_today, clear_compare_cache


@pytest.fixture(autouse=True)
def _clear_cache():
    clear_compare_cache()
    yield
    clear_compare_cache()


def _make_hotel(
    *,
    hotel_id: int = 1,
    name: str = "北京国贸大酒店",
    ctrip_id: str | None = "ct_1001",
    meituan_id: str | None = "mt_8801",
    fliggy_id: str | None = "fg_3001",
) -> HotelBase:
    return HotelBase(
        id=hotel_id,
        name=name,
        district="国贸/CBD",
        address="建国门外大街1号",
        star_rating=4.9,
        latitude=39.9096,
        longitude=116.4586,
        brand="香格里拉集团(香格里拉/嘉里/今旅)",
        star_tier="高端四星/五星",
        price_tier="¥600-1200",
        est_price=880,
        ctrip_id=ctrip_id,
        meituan_id=meituan_id,
        fliggy_id=fliggy_id,
    )


# ---------------------------------------------------------------------------
# 1. Booking URL Builder Tests (app/adapters/booking_links.py)
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "raw_id,expected",
    [
        ("123456", True),
        ("0", True),
        ("ct_1001", False),
        ("mt_8801", False),
        ("fg_3001", False),
        ("123abc", False),
        ("", False),
        (None, False),
    ],
)
def test_is_real_platform_id(raw_id, expected):
    assert is_real_platform_id(raw_id) is expected


@pytest.mark.parametrize(
    "platform,expected_fallback_host,kw_param,ci_param,co_param",
    [
        (Platform.CTRIP, "m.ctrip.com", "keyword", "checkin", "checkout"),
        (Platform.MEITUAN, "i.meituan.com", "keyword", "checkIn", "checkOut"),
        (Platform.FLIGGY, "www.fliggy.com", "keywords", "checkIn", "checkOut"),
    ],
)
@pytest.mark.parametrize(
    "hotel_name",
    [
        "北京国贸大酒店",
        "全季酒店(北京CBD/国贸店) & A座 2号",
        "7天优品·北京西站北广场店 #1?x=1",
    ],
)
def test_booking_urls_synthetic_ids_and_special_chars(
    platform, expected_fallback_host, kw_param, ci_param, co_param, hotel_name
):
    hotel = _make_hotel(name=hotel_name)
    ci, co = "2026-12-28", "2026-12-30"
    url = build_booking_url(platform, hotel, ci, co)
    parsed = urlparse(url)

    assert parsed.scheme in {"http", "https"}
    assert parsed.netloc == expected_fallback_host
    for bad in ("ct_", "mt_", "fg_"):
        assert bad not in url

    qs = parse_qs(parsed.query)
    assert qs[ci_param] == [ci]
    assert qs[co_param] == [co]
    assert qs[kw_param] == [hotel_name]


@pytest.mark.parametrize(
    "platform,builder,expected_host,expected_path_part,ci_param,co_param",
    [
        (
            Platform.CTRIP,
            build_ctrip_booking_url,
            "hotels.ctrip.com",
            "/hotels/998877.html",
            "checkin",
            "checkout",
        ),
        (
            Platform.MEITUAN,
            build_meituan_booking_url,
            "hotel.meituan.com",
            "/665544/",
            "checkIn",
            "checkOut",
        ),
        (
            Platform.FLIGGY,
            build_fliggy_booking_url,
            "hotel.fliggy.com",
            "/hotel_detail2.htm",
            "checkIn",
            "checkOut",
        ),
    ],
)
def test_booking_urls_real_numeric_ids(
    platform, builder, expected_host, expected_path_part, ci_param, co_param
):
    hotel = _make_hotel(
        ctrip_id="998877",
        meituan_id="665544",
        fliggy_id="332211",
    )
    ci, co = "2026-12-28", "2026-12-29"
    url = builder(hotel, ci, co)
    url_via_dispatch = build_booking_url(platform, hotel, ci, co)
    assert url == url_via_dispatch

    parsed = urlparse(url)
    assert parsed.scheme == "https"
    assert parsed.netloc == expected_host
    assert expected_path_part in parsed.path
    qs = parse_qs(parsed.query)
    assert qs[ci_param] == [ci]
    assert qs[co_param] == [co]
    if platform == Platform.FLIGGY:
        assert qs["shid"] == ["332211"]


# ---------------------------------------------------------------------------
# 2. Live OTA Adapter Tests via httpx.MockTransport (app/adapters/live_ota.py)
# ---------------------------------------------------------------------------

ADAPTER_CLASSES = [CtripAdapter, MeituanAdapter, FliggyAdapter]


@pytest.mark.parametrize("adapter_cls", ADAPTER_CLASSES)
@pytest.mark.parametrize(
    "status_code,body,url",
    [
        (403, "<html>Operation Forbidden</html>", None),
        (429, "<html>Too Many Requests</html>", None),
        (200, "<html>Please verify at verify.meituan.com</html>", "https://verify.meituan.com/v2"),
        (200, "<html><script>spiderindefence</script></html>", None),
    ],
)
def test_live_adapters_rate_limited(adapter_cls, status_code, body, url):
    hotel = _make_hotel()

    def handler(request: httpx.Request) -> httpx.Response:
        if url:
            return httpx.Response(
                302,
                headers={"Location": url},
                text="",
            ) if status_code == 302 else httpx.Response(status_code, text=body, request=httpx.Request("GET", url))
        return httpx.Response(status_code, text=body)

    # Note: MockTransport tracks request.url unless redirected; handle redirect cleanly
    def redirect_or_body(request: httpx.Request) -> httpx.Response:
        if url and str(request.url) != url:
            return httpx.Response(302, headers={"Location": url})
        return httpx.Response(status_code, text=body)

    adapter = adapter_cls(transport=httpx.MockTransport(redirect_or_body))
    quotes, result = asyncio.run(adapter.fetch_result(hotel, "2026-12-28", "2026-12-29"))
    assert quotes == []
    assert result.status == PlatformStatus.RATE_LIMITED
    assert result.is_live is False
    assert result.lowest_price is None
    assert result.booking_url.startswith("https://")


@pytest.mark.parametrize("adapter_cls", ADAPTER_CLASSES)
@pytest.mark.parametrize(
    "redirect_url,body",
    [
        ("https://login.taobao.com/member/login.jhtml", "<html><title>登录</title></html>"),
        ("https://passport.ctrip.com/user/login", "<html><title>登录首页</title></html>"),
        (None, "<html><title>登录首页</title><body>账号登录</body></html>"),
    ],
)
def test_live_adapters_auth_required_markers(adapter_cls, redirect_url, body):
    hotel = _make_hotel()

    def handler(request: httpx.Request) -> httpx.Response:
        if redirect_url and str(request.url) != redirect_url:
            return httpx.Response(302, headers={"Location": redirect_url})
        return httpx.Response(200, text=body)

    adapter = adapter_cls(transport=httpx.MockTransport(handler))
    quotes, result = asyncio.run(adapter.fetch_result(hotel, "2026-12-28", "2026-12-29"))
    assert quotes == []
    assert result.status == PlatformStatus.AUTH_REQUIRED
    assert result.is_live is False
    assert result.lowest_price is None


def test_live_adapters_unauthenticated_ssr_shell():
    hotel = _make_hotel()

    ctrip_shell = CtripAdapter(
        transport=httpx.MockTransport(
            lambda req: httpx.Response(
                200,
                text='<html><script>window.__NFES_DATA__={"pathname":"/hotels/list","asPath":"/hotels/list"};</script></html>',
            )
        )
    )
    fliggy_shell = FliggyAdapter(
        transport=httpx.MockTransport(
            lambda req: httpx.Response(
                200,
                text="<html><head><title>飞猪旅行</title></head><body><div>shell</div></body></html>",
            )
        )
    )
    for adapter in (ctrip_shell, fliggy_shell):
        quotes, res = asyncio.run(adapter.fetch_result(hotel, "2026-12-28", "2026-12-29"))
        assert quotes == []
        assert res.status == PlatformStatus.AUTH_REQUIRED
        assert res.is_live is False


@pytest.mark.parametrize("adapter_cls", ADAPTER_CLASSES)
def test_live_adapters_timeout(adapter_cls):
    hotel = _make_hotel()

    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("timed out", request=request)

    adapter = adapter_cls(transport=httpx.MockTransport(handler))
    quotes, result = asyncio.run(adapter.fetch_result(hotel, "2026-12-28", "2026-12-29"))
    assert quotes == []
    assert result.status == PlatformStatus.TIMEOUT
    assert result.is_live is False
    assert result.lowest_price is None


@pytest.mark.parametrize("adapter_cls", ADAPTER_CLASSES)
@pytest.mark.parametrize(
    "status_code,body",
    [
        (500, "Internal Server Error"),
        (200, "not valid json and no embedded script"),
    ],
)
def test_live_adapters_error_responses(adapter_cls, status_code, body):
    hotel = _make_hotel()
    adapter = adapter_cls(
        transport=httpx.MockTransport(lambda req: httpx.Response(status_code, text=body))
    )
    quotes, result = asyncio.run(adapter.fetch_result(hotel, "2026-12-28", "2026-12-29"))
    assert quotes == []
    # Fliggy returns HTML check only if "<html" in text; plain text is ERROR
    assert result.status == PlatformStatus.ERROR
    assert result.is_live is False
    assert result.lowest_price is None


@pytest.mark.parametrize("adapter_cls", ADAPTER_CLASSES)
def test_live_adapters_no_room_and_entity_guard(adapter_cls):
    hotel = _make_hotel()

    # 1. Valid matched hotel with 0 rooms -> NO_ROOM
    matched_empty = {
        "hotelList": [
            {
                "hotelName": "北京国贸大酒店",
                "latitude": 39.9096,
                "longitude": 116.4586,
                "rooms": [],
            }
        ]
    }
    adapter_empty = adapter_cls(
        transport=httpx.MockTransport(lambda req: httpx.Response(200, json=matched_empty))
    )
    quotes, res = asyncio.run(adapter_empty.fetch_result(hotel, "2026-12-28", "2026-12-29"))
    assert quotes == []
    assert res.status == PlatformStatus.NO_ROOM
    assert res.is_live is False

    # 2. Unrelated hotel / faraway coordinates -> rejected by entity-match guard, zero fabricated prices
    unrelated_hotel = {
        "hotelList": [
            {
                "hotelName": "上海外滩完全不相关酒店",
                "latitude": 31.2304,
                "longitude": 121.4737,
                "rooms": [{"roomName": "豪华大床房", "price": 999}],
            }
        ]
    }
    adapter_guard = adapter_cls(
        transport=httpx.MockTransport(lambda req: httpx.Response(200, json=unrelated_hotel))
    )
    quotes2, res2 = asyncio.run(adapter_guard.fetch_result(hotel, "2026-12-28", "2026-12-29"))
    assert quotes2 == []
    assert res2.status == PlatformStatus.NO_ROOM
    assert res2.is_live is False
    assert res2.lowest_price is None


@pytest.mark.parametrize("adapter_cls", ADAPTER_CLASSES)
def test_live_adapters_valid_live_quotes(adapter_cls):
    hotel = _make_hotel()
    valid_payload = {
        "hotelList": [
            {
                "hotelName": "北京国贸大酒店",
                "latitude": 39.9096,
                "longitude": 116.4586,
                "rooms": [
                    {
                        "roomName": "豪华大床房(含双早/免费取消)",
                        "price": 1980,
                        "originalPrice": 2180,
                    },
                    {"roomName": "无效零元占位房", "price": 0},
                    {"roomName": "行政双床房(无早/不可取消)", "price": 2350},
                ],
            }
        ]
    }
    adapter = adapter_cls(
        transport=httpx.MockTransport(lambda req: httpx.Response(200, json=valid_payload))
    )
    quotes, res = asyncio.run(adapter.fetch_result(hotel, "2026-12-28", "2026-12-29"))
    assert res.status == PlatformStatus.LIVE
    assert res.is_live is True
    assert res.quote_count == 2
    assert res.lowest_price == 1980.0
    assert len(quotes) == 2
    assert all(q.price > 0 and q.source and q.fetched_at for q in quotes)
    assert all(q.deep_link == res.booking_url for q in quotes)


# ---------------------------------------------------------------------------
# 3. Database Suggest & Paging Tests (app/database.py)
# ---------------------------------------------------------------------------


def test_suggest_hotels_ranking_and_hot_query():
    assert suggest_hotels("", limit=0) == []

    hot = suggest_hotels("", limit=6)
    assert len(hot) == 6
    assert all(s.match_type == "hot" for s in hot)
    # Hot query diversifies across districts
    assert len({s.district for s in hot}) >= 4

    # Exact / prefix / substring name priority over district / address
    by_name = suggest_hotels("北京国贸大酒店", limit=5)
    assert len(by_name) >= 1
    assert by_name[0].name == "北京国贸大酒店"
    assert by_name[0].match_type == "name"

    # District match
    by_district = suggest_hotels("国贸/CBD", limit=10)
    assert len(by_district) >= 1
    assert any(s.match_type == "district" and s.district == "国贸/CBD" for s in by_district)

    # Computed brand match (brand is not a SQL column)
    by_brand = suggest_hotels("奢华独立", limit=5)
    assert len(by_brand) >= 1
    assert all(s.match_type == "brand" and "奢华独立" in s.brand for s in by_brand)

    # Address match
    by_addr = suggest_hotels("建国门外大街", limit=10)
    assert len(by_addr) >= 1
    assert any("建国门外大街" in s.address for s in by_addr)


def test_search_hotels_paged_total_and_slices():
    page1, total1 = search_hotels_paged(district="朝阳区", limit=10, offset=0)
    page2, total2 = search_hotels_paged(district="朝阳区", limit=10, offset=10)
    assert total1 == total2
    assert total1 > 20
    assert len(page1) == 10
    assert len(page2) == 10
    assert {h.id for h in page1}.isdisjoint({h.id for h in page2})


# ---------------------------------------------------------------------------
# 4. API Validation, Beijing UTC+8 Defaults & 4-Dimension Filters
# ---------------------------------------------------------------------------


def test_api_4dim_filters_and_compare_validation():
    today = beijing_today()
    ci_ok = (today + timedelta(days=1)).isoformat()
    co_ok = (today + timedelta(days=2)).isoformat()

    with TestClient(app) as client:
        # 4-dimension filter combination
        params = {
            "district": "朝阳区",
            "brand": "亚朵集团(亚朵/萨和/轻居)",
            "star_tier": "舒适中端",
            "price_tier": "¥300-600",
            "limit": 20,
            "offset": 0,
        }
        r_filtered = client.get("/api/hotels", params=params)
        assert r_filtered.status_code == 200
        body = r_filtered.json()
        assert body["total"] >= body["returned"] >= 1
        for h in body["hotels"]:
            assert h["district"] == "朝阳区"
            assert h["brand"] == "亚朵集团(亚朵/萨和/轻居)"
            assert h["star_tier"] == "舒适中端"
            assert h["price_tier"] == "¥300-600"

        hotel_id = body["hotels"][0]["id"]

        # Dynamic Beijing UTC+8 default dates when omitted or blank
        r_def = client.get(f"/api/hotels/{hotel_id}/compare")
        assert r_def.status_code == 200
        assert r_def.json()["checkin"] == today.isoformat()
        assert r_def.json()["checkout"] == (today + timedelta(days=1)).isoformat()

        r_blank = client.get(f"/api/hotels/{hotel_id}/compare?checkin=&checkout=")
        assert r_blank.status_code == 200
        assert r_blank.json()["checkin"] == today.isoformat()

        # Nonexistent hotel -> 404
        assert client.get("/api/hotels/99999999/compare").status_code == 404

        # Invalid dates -> HTTP 400
        bad_cases = [
            ("2026-13-01", co_ok),
            ("not-a-date", co_ok),
            ((today - timedelta(days=2)).isoformat(), co_ok),
            (ci_ok, ci_ok),
            (co_ok, ci_ok),
            (ci_ok, (today + timedelta(days=35)).isoformat()),
        ]
        for bad_ci, bad_co in bad_cases:
            r_bad = client.get(
                f"/api/hotels/{hotel_id}/compare",
                params={"checkin": bad_ci, "checkout": bad_co},
            )
            assert r_bad.status_code == 400, f"Expected 400 for {bad_ci}..{bad_co}"
            assert isinstance(r_bad.json().get("detail"), str) and r_bad.json()["detail"]
