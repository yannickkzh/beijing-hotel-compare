from pydantic import BaseModel, Field
from typing import Optional, List
from enum import Enum


class Platform(str, Enum):
    BOOKING = "booking"              # Booking.com
    TRIP_COM = "trip_com"            # Trip.com（携程海外版）
    AGODA = "agoda"                  # Agoda
    GOOGLE_HOTELS = "google_hotels"  # Google Hotels 国际聚合


class BedType(str, Enum):
    KING = "大床"
    TWIN = "双床"
    FAMILY = "家庭房"
    OTHER = "其他"


class CancelPolicy(str, Enum):
    FREE = "免费取消"
    NON_REFUNDABLE = "不可取消"
    PARTIAL = "限时取消"


class PlatformStatus(str, Enum):
    LIVE = "live"
    NO_ROOM = "no_room"
    RATE_LIMITED = "rate_limited"
    AUTH_REQUIRED = "auth_required"
    TIMEOUT = "timeout"
    ERROR = "error"


class HotelBase(BaseModel):
    id: int
    name: str
    name_en: str = ""
    district: str          # 所属商圈/行政区，如 国贸/CBD、王府井、三里屯
    address: str
    star_rating: float     # 星级/评分
    latitude: float
    longitude: float
    brand: str = "其他/独立酒店"
    star_tier: str = "舒适中端"
    price_tier: str = "¥300-600"
    est_price: int = 450
    distance_km: Optional[float] = None
    nearest_subway: Optional[str] = None
    subway_lines: List[str] = Field(default_factory=list)
    cached_lowest_price: Optional[float] = None
    price_source: str = "参考档位价"
    price_updated_label: Optional[str] = None
    ctrip_id: Optional[str] = None
    meituan_id: Optional[str] = None
    fliggy_id: Optional[str] = None


class RawRoomQuote(BaseModel):
    """各平台采集到的原始房型报价"""
    platform: Platform
    hotel_id: int
    raw_room_name: str
    price: float                   # 含税实付总价（元/晚）
    original_price: Optional[float] = None
    is_member_only: bool = False   # 是否需要特定会员/新客门槛
    member_tag: Optional[str] = None
    deep_link: str = ""
    source: str = ""
    fetched_at: str = ""


class PlatformFetchResult(BaseModel):
    """单个 OTA 平台的抓取状态与跳转摘要"""
    platform: Platform
    platform_label: str
    status: PlatformStatus
    status_message: str
    source: str
    booking_url: str
    quote_count: int = 0
    lowest_price: Optional[float] = None
    latency_ms: int = 0
    fetched_at: str
    is_live: bool = False


class NormalizedRoomQuote(RawRoomQuote):
    """经过标准化清洗后的房型报价"""
    bed_type: BedType
    breakfast_count: int           # 0=无早, 1=单早, 2=双早
    cancel_policy: CancelPolicy
    has_window: Optional[bool] = True
    standard_key: str              # 用于跨平台同款房型对齐的标准键


class RoomComparisonGroup(BaseModel):
    """同一标准房型下的多平台比价组"""
    standard_key: str
    bed_type: BedType
    breakfast_count: int
    cancel_policy: CancelPolicy
    has_window: Optional[bool]
    lowest_price: float
    highest_price: float
    savings: float                 # 比最高价省多少钱
    lowest_platform: Platform
    quotes: List[NormalizedRoomQuote]


class HotelCompareResponse(BaseModel):
    hotel: HotelBase
    checkin: str
    checkout: str
    nights: int
    cache_hit: bool
    groups: List[RoomComparisonGroup]
    fetched_at: str = ""
    cache_expires_in_seconds: int = 0
    platform_statuses: List[PlatformFetchResult] = Field(default_factory=list)
    has_live_quotes: bool = False
    partial_failure: bool = False
    # Rate Parity（价格一致性）收益管理诊断字段
    parity_status: str = "no_data"
    parity_label: str = "暂无多渠道报价"
    parity_label_en: str = "Insufficient multi-channel data"
    disparity_amount: float = 0.0
    disparity_pct: float = 0.0


class HotelSuggestion(BaseModel):
    id: int
    name: str
    district: str
    address: str
    brand: str
    star_tier: str
    price_tier: str
    est_price: int
    star_rating: float
    match_type: str


class HotelSuggestResponse(BaseModel):
    query: str
    suggestions: List[HotelSuggestion]
