from contextlib import asynccontextmanager
from datetime import timedelta
from pathlib import Path
from typing import Optional
from fastapi import FastAPI, HTTPException, Query
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from app.database import (
    get_analytics_summary,
    get_districts,
    get_filter_options,
    get_hotel_by_id,
    init_db,
    search_hotels_paged,
    suggest_hotels,
)
from app.models import CancelPolicy, HotelCompareResponse, HotelSuggestResponse
from app.service import DateValidationError, beijing_today, compare_hotel_prices

STATIC_DIR = Path(__file__).resolve().parent / "static"


@asynccontextmanager
async def lifespan(app: FastAPI):
    init_db()
    yield


app = FastAPI(
    title="北京酒店全网比价系统 (MVP)",
    description="类似识货的北京酒店多平台（携程/美团/飞猪）实时比价引擎",
    version="0.2.0",
    lifespan=lifespan,
)

app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")


@app.get("/")
async def index():
    return FileResponse(str(STATIC_DIR / "index.html"))


@app.get("/api/districts")
async def list_districts():
    return {"districts": get_districts()}


@app.get("/api/filters")
async def list_filters():
    return get_filter_options()


@app.get("/api/analytics")
async def analytics_summary():
    """作品集看板统计接口：北京酒店分销规模、区域分布、星级结构与渠道胜率。"""
    return get_analytics_summary()


@app.get("/api/hotels/suggest", response_model=HotelSuggestResponse)
async def hotel_suggestions(
    q: str = Query("", max_length=100, description="搜索联想关键词"),
    limit: int = Query(10, ge=1, le=20, description="返回联想建议数量"),
):
    suggestions = suggest_hotels(query=q, limit=limit)
    return HotelSuggestResponse(query=q, suggestions=suggestions)


@app.get("/api/hotels")
async def list_hotels(
    q: str = Query("", description="酒店名称或地址关键词"),
    district: str = Query("", description="北京行政区筛选"),
    subway_line: str = Query("", description="北京地铁线路筛选"),
    subway_station: str = Query("", description="北京具体地铁站筛选"),
    min_rating: Optional[float] = Query(None, ge=0, le=5, description="最低用户评分"),
    brand: str = Query("", description="酒店品牌筛选"),
    star_tier: str = Query("", description="星级档次筛选"),
    price_tier: str = Query("", description="价格区间筛选"),
    anchor: str = Query("tiananmen", description="距离参考地标ID"),
    max_distance_km: Optional[float] = Query(None, gt=0, description="最大距离（公里）"),
    sort: str = Query("recommended", description="排序：recommended/price_asc/price_desc/distance_asc/rating_desc"),
    live_only: bool = Query(False, description="仅看已绑定实时比价源的门店"),
    checkin: str = Query("", description="入住日期 YYYY-MM-DD（用于匹配对应日期快照）"),
    checkout: str = Query("", description="离店日期 YYYY-MM-DD（用于匹配对应日期快照）"),
    limit: int = Query(100, ge=1, le=200, description="每页返回酒店数量"),
    offset: int = Query(0, ge=0, description="分页偏移量"),
):
    hotels, total = search_hotels_paged(
        query=q,
        district=district,
        brand=brand,
        star_tier=star_tier,
        price_tier=price_tier,
        subway_line=subway_line,
        subway_station=subway_station,
        min_rating=min_rating,
        anchor=anchor,
        max_distance_km=max_distance_km,
        sort=sort,
        live_only=live_only,
        checkin=checkin,
        checkout=checkout,
        limit=limit,
        offset=offset,
    )
    return {
        "total": total,
        "returned": len(hotels),
        "limit": limit,
        "offset": offset,
        "anchor": anchor,
        "subway_station": subway_station,
        "sort": sort,
        "hotels": hotels,
    }


@app.get("/api/hotels/{hotel_id}/compare", response_model=HotelCompareResponse)
async def compare_hotel(
    hotel_id: int,
    checkin: Optional[str] = Query(None, description="入住日期 YYYY-MM-DD"),
    checkout: Optional[str] = Query(None, description="离店日期 YYYY-MM-DD"),
    bed_type: Optional[str] = Query(None, description="床型过滤：大床/双床/家庭房"),
    min_breakfast: int = Query(0, ge=0, le=2, description="最少早餐份数"),
    free_cancel_only: bool = Query(False, description="仅看免费取消"),
    force_refresh: bool = Query(False, description="强制跳过缓存刷新"),
):
    hotel = get_hotel_by_id(hotel_id)
    if not hotel:
        raise HTTPException(status_code=404, detail="未找到该北京酒店")

    today = beijing_today()
    resolved_checkin = (checkin or "").strip() or today.isoformat()
    resolved_checkout = (checkout or "").strip() or (today + timedelta(days=1)).isoformat()

    try:
        result = await compare_hotel_prices(
            hotel,
            checkin=resolved_checkin,
            checkout=resolved_checkout,
            force_refresh=force_refresh,
        )
    except DateValidationError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    filtered_groups = []
    for g in result.groups:
        if bed_type and g.bed_type.value != bed_type:
            continue
        if g.breakfast_count < min_breakfast:
            continue
        if free_cancel_only and g.cancel_policy != CancelPolicy.FREE:
            continue
        filtered_groups.append(g)

    return result.model_copy(update={"groups": filtered_groups})
