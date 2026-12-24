import asyncio
import json
from datetime import timedelta
from urllib.parse import urlparse

import httpx
import pytest
from fastapi.testclient import TestClient

from app import service
from app.adapters.live_ota import CtripAdapter, FliggyAdapter, MeituanAdapter
from app.main import app
from app.matcher import is_same_hotel, normalize_room_quote
from app.models import (
    BedType,
    CancelPolicy,
    HotelBase,
    Platform,
    PlatformStatus,
    RawRoomQuote,
)
from app.service import beijing_today, clear_compare_cache, compare_hotel_prices


@pytest.fixture(autouse=True)
def _reset_cache():
    clear_compare_cache()
    yield
    clear_compare_cache()


def _make_sample_hotel() -> HotelBase:
    return HotelBase(
        id=1,
        name="北京国贸大酒店",
        district="国贸/CBD",
        address="建国门外大街1号",
        star_rating=4.9,
        latitude=39.9096,
        longitude=116.4586,
        brand="香格里拉集团(香格里拉/嘉里/今旅)",
        star_tier="高端四星/五星",
        price_tier="¥600-1200",
        est_price=880,
        ctrip_id="ct_1001",
        meituan_id="mt_8801",
        fliggy_id="fg_3001",
    )


def _assert_valid_booking_url(url: str) -> None:
    parsed = urlparse(url)
    assert parsed.scheme in {"http", "https"}
    assert parsed.netloc
    for bad_prefix in ("ct_", "mt_", "fg_"):
        assert bad_prefix not in url


def _build_live_mock_adapters():
    ctrip_html = (
        "<html><head><title>携程酒店</title></head><body><script>"
        "window.__NFES_DATA__ = "
        + json.dumps(
            {
                "hotelList": [
                    {
                        "hotelName": "北京国贸大酒店",
                        "latitude": 39.9097,
                        "longitude": 116.4587,
                        "rooms": [
                            {"roomName": "豪华大床房(无早/免费取消)", "price": 1880},
                            {"roomName": "行政双床房(含双早/免费取消)", "price": 2380},
                            {"roomName": "特惠大床房(无窗/不可取消)", "price": 1650},
                        ],
                    }
                ]
            },
            ensure_ascii=False,
        )
        + ";</script></body></html>"
    )

    meituan_json = {
        "data": {
            "searchresult": [
                {
                    "name": "北京国贸大酒店",
                    "lat": 39.9096,
                    "lng": 116.4586,
                    "rooms": [
                        {
                            "roomName": "高级大床房(无早·可免费取消)",
                            "salePrice": 1790,
                            "originalPrice": 1980,
                            "isMemberOnly": True,
                            "memberTag": "美团黑钻专享",
                        },
                        {"roomName": "标准双床房(2份早餐·免费取消)", "salePrice": 2290},
                    ],
                }
            ]
        }
    }

    fliggy_html = (
        "<html><body><script>window.__INITIAL_STATE__ = "
        + json.dumps(
            {
                "hotelList": [
                    {
                        "hotelName": "北京国贸大酒店",
                        "latitude": 39.9096,
                        "longitude": 116.4586,
                        "roomList": [
                            {"roomName": "精选大床房(无早/免费取消)", "price": 1850},
                            {"roomName": "尊享双床房(含2早/免费取消)", "price": 2350},
                        ],
                    }
                ]
            },
            ensure_ascii=False,
        )
        + ";</script></body></html>"
    )

    def ctrip_handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            headers={"content-type": "text/html; charset=utf-8"},
            text=ctrip_html,
        )

    def meituan_handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=meituan_json)

    def fliggy_handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            headers={"content-type": "text/html; charset=utf-8"},
            text=fliggy_html,
        )

    return [
        CtripAdapter(transport=httpx.MockTransport(ctrip_handler)),
        MeituanAdapter(transport=httpx.MockTransport(meituan_handler)),
        FliggyAdapter(transport=httpx.MockTransport(fliggy_handler)),
    ]


def test_hotel_entity_resolution():
    # 北京国贸大酒店 vs 稍有差异的平台名称，距离极近 -> 应判定为同一家
    assert (
        is_same_hotel(
            "北京国贸大酒店",
            39.9096,
            116.4586,
            "国贸大酒店(北京CBD店)",
            39.9098,
            116.4587,
        )
        is True
    )

    # 距离超过 200 米 -> 应判定为不同酒店
    assert (
        is_same_hotel(
            "全季酒店(北京西单店)",
            39.9012,
            116.3742,
            "全季酒店(北京王府井店)",
            39.9142,
            116.4105,
        )
        is False
    )


def test_room_normalization_alignment():
    q1 = normalize_room_quote(
        RawRoomQuote(
            platform=Platform.CTRIP,
            hotel_id=1,
            raw_room_name="豪华大床房(无早/免费取消)",
            price=520.0,
        )
    )
    q2 = normalize_room_quote(
        RawRoomQuote(
            platform=Platform.MEITUAN,
            hotel_id=1,
            raw_room_name="高级大床房(无早·可免费取消)",
            price=480.0,
        )
    )
    assert q1.bed_type == BedType.KING
    assert q1.breakfast_count == 0
    assert q1.cancel_policy == CancelPolicy.FREE
    assert q1.standard_key == q2.standard_key


def test_api_endpoints():
    today = beijing_today()
    ci = (today + timedelta(days=1)).isoformat()
    co = (today + timedelta(days=2)).isoformat()

    with TestClient(app) as client:
        # 1. 首页与筛选项
        r_home = client.get("/")
        assert r_home.status_code == 200

        r_dist = client.get("/api/districts")
        assert r_dist.status_code == 200
        assert "国贸/CBD" in r_dist.json()["districts"]

        r_filters = client.get("/api/filters")
        assert r_filters.status_code == 200
        assert len(r_filters.json()["brands"]) >= 10

        # 2. 联想建议接口
        r_suggest_empty = client.get("/api/hotels/suggest?limit=5")
        assert r_suggest_empty.status_code == 200
        assert len(r_suggest_empty.json()["suggestions"]) == 5

        r_suggest_kw = client.get("/api/hotels/suggest?q=国贸&limit=8")
        assert r_suggest_kw.status_code == 200
        suggestions = r_suggest_kw.json()["suggestions"]
        assert len(suggestions) >= 1
        assert any("国贸" in s["name"] or "国贸" in s["district"] for s in suggestions)

        # 3. 酒店分页与真实总数
        r_hotels = client.get("/api/hotels?q=国贸&limit=5&offset=0")
        assert r_hotels.status_code == 200
        payload = r_hotels.json()
        assert payload["total"] >= payload["returned"]
        assert payload["limit"] == 5
        assert payload["offset"] == 0
        hotels = payload["hotels"]
        assert 1 <= len(hotels) <= 5
        hotel_id = hotels[0]["id"]

        # 4. 非法日期校验（应返回 400 中文 detail，禁止 500）
        r_bad_fmt = client.get(f"/api/hotels/{hotel_id}/compare?checkin=2026/12/25&checkout={co}")
        assert r_bad_fmt.status_code == 400
        assert "YYYY-MM-DD" in r_bad_fmt.json()["detail"]

        past_day = (today - timedelta(days=1)).isoformat()
        r_past = client.get(f"/api/hotels/{hotel_id}/compare?checkin={past_day}&checkout={co}")
        assert r_past.status_code == 400
        assert "早于今天" in r_past.json()["detail"]

        r_order = client.get(f"/api/hotels/{hotel_id}/compare?checkin={co}&checkout={ci}")
        assert r_order.status_code == 400
        assert "晚于入住日期" in r_order.json()["detail"]

        too_far = (today + timedelta(days=40)).isoformat()
        r_long = client.get(f"/api/hotels/{hotel_id}/compare?checkin={ci}&checkout={too_far}")
        assert r_long.status_code == 400
        assert "30 晚" in r_long.json()["detail"]

        # 5. 默认日期比价 & 真实状态矩阵（绝不返回 500，绝不返回假 ct_/mt_/fg_ 链接）
        r_default = client.get(f"/api/hotels/{hotel_id}/compare")
        assert r_default.status_code == 200
        default_data = r_default.json()
        assert default_data["checkin"] == today.isoformat()
        assert default_data["checkout"] == (today + timedelta(days=1)).isoformat()
        assert len(default_data["platform_statuses"]) == 3
        for st in default_data["platform_statuses"]:
            _assert_valid_booking_url(st["booking_url"])

        # 6. 指定未来日期比价
        r_cmp1 = client.get(f"/api/hotels/{hotel_id}/compare?checkin={ci}&checkout={co}")
        assert r_cmp1.status_code == 200
        data1 = r_cmp1.json()
        assert data1["cache_hit"] is False
        assert len(data1["platform_statuses"]) == 3
        for st in data1["platform_statuses"]:
            _assert_valid_booking_url(st["booking_url"])

        if any(
            s["status"] in {"live", "no_room", "rate_limited", "auth_required"}
            for s in data1["platform_statuses"]
        ):
            r_cmp2 = client.get(f"/api/hotels/{hotel_id}/compare?checkin={ci}&checkout={co}")
            assert r_cmp2.status_code == 200
            assert r_cmp2.json()["cache_hit"] is True


def test_live_mock_transport_parsing_filters_and_cache(monkeypatch):
    adapters = _build_live_mock_adapters()
    monkeypatch.setattr(service, "ADAPTERS", adapters)

    today = beijing_today()
    ci = (today + timedelta(days=2)).isoformat()
    co = (today + timedelta(days=4)).isoformat()

    with TestClient(app) as client:
        hotel_id = client.get("/api/hotels?q=国贸&limit=1").json()["hotels"][0]["id"]

        # 首次抓取 -> cache_hit=False，解析全部 3 平台真实报价
        r1 = client.get(f"/api/hotels/{hotel_id}/compare?checkin={ci}&checkout={co}")
        assert r1.status_code == 200
        d1 = r1.json()
        assert d1["cache_hit"] is False
        assert d1["nights"] == 2
        assert d1["has_live_quotes"] is True
        assert d1["partial_failure"] is False
        assert d1["cache_expires_in_seconds"] == 900
        assert len(d1["platform_statuses"]) == 3
        for st in d1["platform_statuses"]:
            assert st["status"] == PlatformStatus.LIVE.value
            assert st["is_live"] is True
            assert st["quote_count"] >= 2
            assert st["source"]
            assert st["fetched_at"]
            _assert_valid_booking_url(st["booking_url"])

        total_groups = len(d1["groups"])
        assert total_groups >= 3

        # 缓存命中 + 房型筛选（验证筛选不会破坏缓存的 groups）
        r_twin = client.get(
            f"/api/hotels/{hotel_id}/compare?checkin={ci}&checkout={co}&bed_type=双床&min_breakfast=2&free_cancel_only=true"
        )
        assert r_twin.status_code == 200
        d_twin = r_twin.json()
        assert d_twin["cache_hit"] is True
        assert len(d_twin["groups"]) == 1
        assert d_twin["groups"][0]["bed_type"] == "双床"
        assert d_twin["groups"][0]["breakfast_count"] == 2
        assert d_twin["groups"][0]["cancel_policy"] == "免费取消"
        assert d_twin["groups"][0]["lowest_price"] == 2290.0

        # 大床筛选仍能从完整缓存返回
        r_king = client.get(
            f"/api/hotels/{hotel_id}/compare?checkin={ci}&checkout={co}&bed_type=大床"
        )
        assert r_king.status_code == 200
        d_king = r_king.json()
        assert d_king["cache_hit"] is True
        assert all(g["bed_type"] == "大床" for g in d_king["groups"])

        # 无过滤条件重新查询，缓存总数未被前两次筛选污染
        r_all = client.get(f"/api/hotels/{hotel_id}/compare?checkin={ci}&checkout={co}")
        assert r_all.status_code == 200
        assert r_all.json()["cache_hit"] is True
        assert len(r_all.json()["groups"]) == total_groups

        # force_refresh=True 强制绕过缓存
        r_refresh = client.get(
            f"/api/hotels/{hotel_id}/compare?checkin={ci}&checkout={co}&force_refresh=true"
        )
        assert r_refresh.status_code == 200
        assert r_refresh.json()["cache_hit"] is False


def test_degraded_statuses_and_transient_no_cache():
    hotel = _make_sample_hotel()
    today = beijing_today()
    ci = (today + timedelta(days=3)).isoformat()
    co = (today + timedelta(days=4)).isoformat()

    # 场景 A：部分平台风控/登录墙，部分平台实时成功 -> 保留有效报价并允许缓存
    def ctrip_ssr_shell(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            text='<html><script>window.__NFES_DATA__={"pathname":"/hotels/list","asPath":"/hotels/list"};</script></html>',
        )

    def meituan_403(request: httpx.Request) -> httpx.Response:
        return httpx.Response(403, text="<html>Operation Forbidden</html>")

    def fliggy_live(request: httpx.Request) -> httpx.Response:
        payload = {
            "hotelList": [
                {
                    "hotelName": "北京国贸大酒店",
                    "rooms": [{"roomName": "精选大床房(含早/免费取消)", "price": 1920}],
                }
            ]
        }
        return httpx.Response(200, json=payload)

    partial_adapters = [
        CtripAdapter(transport=httpx.MockTransport(ctrip_ssr_shell)),
        MeituanAdapter(transport=httpx.MockTransport(meituan_403)),
        FliggyAdapter(transport=httpx.MockTransport(fliggy_live)),
    ]

    resp = asyncio.run(compare_hotel_prices(hotel, ci, co, adapters=partial_adapters))
    assert resp.has_live_quotes is True
    assert resp.partial_failure is True
    assert resp.cache_expires_in_seconds == 900
    status_map = {s.platform: s for s in resp.platform_statuses}
    assert status_map[Platform.CTRIP].status == PlatformStatus.AUTH_REQUIRED
    assert status_map[Platform.MEITUAN].status == PlatformStatus.RATE_LIMITED
    assert status_map[Platform.FLIGGY].status == PlatformStatus.LIVE
    assert len(resp.groups) == 1

    # 场景 B：全部 3 个平台发生瞬时超时/异常 -> 不写入缓存（cache_expires_in_seconds=0）
    clear_compare_cache()

    def timeout_handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("timeout", request=request)

    def error_handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(502, text="Bad Gateway")

    transient_adapters = [
        CtripAdapter(transport=httpx.MockTransport(timeout_handler)),
        MeituanAdapter(transport=httpx.MockTransport(timeout_handler)),
        FliggyAdapter(transport=httpx.MockTransport(error_handler)),
    ]

    r_fail1 = asyncio.run(compare_hotel_prices(hotel, ci, co, adapters=transient_adapters))
    assert r_fail1.has_live_quotes is False
    assert r_fail1.partial_failure is True
    assert r_fail1.cache_expires_in_seconds == 0

    r_fail2 = asyncio.run(compare_hotel_prices(hotel, ci, co, adapters=transient_adapters))
    assert r_fail2.cache_hit is False
