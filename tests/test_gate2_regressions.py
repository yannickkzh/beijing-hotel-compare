import asyncio
import math

import httpx
import pytest
from fastapi.testclient import TestClient

from app import service
from app.adapters.live_ota import CtripAdapter, FliggyAdapter, MeituanAdapter
from app.main import app
from app.models import HotelBase, PlatformStatus
from app.service import clear_compare_cache


@pytest.fixture(autouse=True)
def _reset_cache():
    clear_compare_cache()
    yield
    clear_compare_cache()


def _make_hotel() -> HotelBase:
    return HotelBase(
        id=1,
        name="北京国贸大酒店",
        district="国贸/CBD",
        address="建国门外大街1号",
        star_rating=4.9,
        latitude=39.9096,
        longitude=116.4586,
    )


@pytest.mark.parametrize("adapter_cls", [CtripAdapter, MeituanAdapter, FliggyAdapter])
@pytest.mark.parametrize("bad_price", ["inf", "-inf", "Infinity", "1e309", "nan"])
def test_non_finite_prices_rejected(adapter_cls, bad_price):
    """Non-finite price strings like 'inf'/'1e309' must not produce price=inf or JSON price=null."""
    hotel = _make_hotel()
    payload = {
        "hotelList": [
            {
                "hotelName": hotel.name,
                "latitude": hotel.latitude,
                "longitude": hotel.longitude,
                "rooms": [{"roomName": "测试大床房", "price": bad_price}],
            }
        ]
    }
    adapter = adapter_cls(
        transport=httpx.MockTransport(lambda req: httpx.Response(200, json=payload))
    )
    quotes, res = asyncio.run(adapter.fetch_result(hotel, "2026-12-28", "2026-12-29"))
    assert all(math.isfinite(q.price) and q.price > 0 for q in quotes)
    assert quotes == []
    assert res.status == PlatformStatus.NO_ROOM
    assert res.lowest_price is None


def test_compare_api_never_serializes_null_price_from_inf(monkeypatch):
    """HTTP /compare must never return price=null / highest_price=null / savings=null from 'inf'."""
    payload = {
        "hotelList": [
            {
                "hotelName": "北京国贸大酒店",
                "latitude": 39.9096,
                "longitude": 116.4586,
                "rooms": [
                    {"roomName": "正常大床房", "price": 500},
                    {"roomName": "异常无穷大房", "price": "inf"},
                ],
            }
        ]
    }
    monkeypatch.setattr(
        service,
        "ADAPTERS",
        [
            CtripAdapter(transport=httpx.MockTransport(lambda req: httpx.Response(200, json=payload))),
            MeituanAdapter(transport=httpx.MockTransport(lambda req: httpx.Response(403, text="blocked"))),
            FliggyAdapter(transport=httpx.MockTransport(lambda req: httpx.Response(403, text="blocked"))),
        ],
    )
    with TestClient(app) as client:
        r = client.get("/api/hotels/1/compare")
        assert r.status_code == 200
        data = r.json()
        for g in data["groups"]:
            assert isinstance(g["lowest_price"], (int, float))
            assert isinstance(g["highest_price"], (int, float))
            assert isinstance(g["savings"], (int, float))
            for q in g["quotes"]:
                assert isinstance(q["price"], (int, float)) and q["price"] > 0


def test_sql_like_wildcards_escaped_in_hotel_search():
    """Literal '%' or '_' search queries should not act as SQL LIKE wildcards matching all 4747 hotels."""
    with TestClient(app) as client:
        for wildcard in ("%", "_"):
            r_list = client.get("/api/hotels", params={"q": wildcard, "limit": 10})
            r_sugg = client.get("/api/hotels/suggest", params={"q": wildcard, "limit": 10})
            assert r_list.status_code == 200
            assert r_sugg.status_code == 200
            assert r_list.json()["total"] == 0, (
                f"Expected 0 matches for literal {wildcard!r}, got {r_list.json()['total']}"
            )


@pytest.mark.parametrize("bad_coord", ["inf", "-inf", "nan"])
def test_non_finite_coordinates_do_not_crash_adapter(bad_coord):
    """Non-finite candidate coordinates must not crash haversine_distance with ValueError."""
    hotel = _make_hotel()
    payload = {
        "hotelList": [
            {
                "hotelName": "其他酒店",
                "latitude": bad_coord,
                "longitude": 116.4586,
                "rooms": [{"roomName": "大床房", "price": 500}],
            },
            {
                "hotelName": hotel.name,
                "latitude": hotel.latitude,
                "longitude": hotel.longitude,
                "rooms": [{"roomName": "标准大床房", "price": 880}],
            },
        ]
    }
    adapter = CtripAdapter(
        transport=httpx.MockTransport(lambda req: httpx.Response(200, json=payload))
    )
    quotes, res = asyncio.run(adapter.fetch_result(hotel, "2026-12-28", "2026-12-29"))
    assert res.status == PlatformStatus.LIVE
    assert len(quotes) == 1
    assert quotes[0].price == 880.0
