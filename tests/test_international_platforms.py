import asyncio
import httpx
from app.adapters.booking_links import build_booking_url
from app.adapters.google_hotels import fetch_all_international_platforms
from app.models import HotelBase, Platform, PlatformStatus


def _sample_hotel() -> HotelBase:
    return HotelBase(
        id=1,
        name="北京国贸大酒店",
        district="朝阳区",
        address="建国门外大街1号",
        star_rating=4.9,
        latitude=39.9096,
        longitude=116.4586,
    )


def test_international_booking_urls():
    hotel = _sample_hotel()
    for p in (Platform.BOOKING, Platform.TRIP_COM, Platform.AGODA, Platform.GOOGLE_HOTELS):
        url = build_booking_url(p, hotel, "2026-12-25", "2026-12-26")
        assert url.startswith("https://")
        assert "2026-12-25" in url
        assert "2026-12-26" in url


def test_serpapi_splits_into_four_platforms():
    hotel = _sample_hotel()

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "prices": [
                    {
                        "source": "Booking.com",
                        "rate_per_night": {"extracted_lowest": 1980},
                        "link": "https://www.booking.com/hotel/cn/china-world-summit-wing.html",
                    },
                    {
                        "source": "Trip.com",
                        "rate_per_night": {"extracted_lowest": 1850},
                        "link": "https://www.trip.com/hotels/beijing-hotel-detail-123/",
                    },
                    {
                        "source": "Agoda",
                        "rate_per_night": {"extracted_lowest": 1920},
                        "link": "https://www.agoda.com/china-world-summit-wing/hotel/beijing-cn.html",
                    },
                    {
                        "source": "Expedia",
                        "rate_per_night": {"extracted_lowest": 2010},
                        "link": "https://www.expedia.com/beijing-hotels/",
                    },
                ]
            },
        )

    transport = httpx.MockTransport(handler)
    quotes, statuses = asyncio.run(
        fetch_all_international_platforms(
            hotel, "2026-12-25", "2026-12-26", api_key="test_key", transport=transport
        )
    )
    assert len(quotes) == 4
    assert len(statuses) == 4
    by_platform = {s.platform: s for s in statuses}
    assert by_platform[Platform.BOOKING].status == PlatformStatus.LIVE
    assert by_platform[Platform.BOOKING].lowest_price == 1980
    assert by_platform[Platform.TRIP_COM].lowest_price == 1850
    assert by_platform[Platform.AGODA].lowest_price == 1920
    assert by_platform[Platform.GOOGLE_HOTELS].lowest_price == 2010


def test_missing_serpapi_key_is_honest():
    hotel = _sample_hotel()
    quotes, statuses = asyncio.run(
        fetch_all_international_platforms(hotel, "2026-12-25", "2026-12-26", api_key="")
    )
    assert quotes == []
    assert len(statuses) == 4
    assert all(s.status == PlatformStatus.AUTH_REQUIRED for s in statuses)
