from abc import ABC, abstractmethod
from typing import List, Optional, Tuple
import httpx
from app.models import HotelBase, Platform, PlatformFetchResult, RawRoomQuote


class BaseOTAAdapter(ABC):
    """OTA 平台采集适配器基类"""
    platform: Platform

    @abstractmethod
    async def fetch_result(
        self,
        hotel: HotelBase,
        checkin: str,
        checkout: str,
        client: Optional[httpx.AsyncClient] = None,
    ) -> Tuple[List[RawRoomQuote], PlatformFetchResult]:
        raise NotImplementedError

    async def fetch_quotes(
        self, hotel: HotelBase, checkin: str, checkout: str
    ) -> List[RawRoomQuote]:
        quotes, _ = await self.fetch_result(hotel, checkin, checkout)
        return quotes
