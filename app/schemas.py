from datetime import date, datetime
from pydantic import BaseModel, Field, HttpUrl, field_validator


class RouteCreate(BaseModel):
    departure_city: str
    arrival_city: str
    airline: str = ""
    departure_date: date | None = None
    return_date: date | None = None
    trip_type: str = "one_way"
    adults: int = Field(default=1, ge=1, le=9)
    cabin_class: str = "economy"
    target_price: float | None = Field(default=None, ge=0)
    currency: str = Field(default="CNY", min_length=3, max_length=3)
    enabled: bool = True


class RouteOut(BaseModel):
    id: int
    departure_city: str
    arrival_city: str
    airline: str
    departure_date: date | None
    return_date: date | None
    trip_type: str
    adults: int
    cabin_class: str
    target_price: float | None
    currency: str
    enabled: bool
    created_at: datetime

    class Config:
        from_attributes = True


class PriceCreate(BaseModel):
    price: float
    cabin_class: str = "economy"
    source: str


class PriceOut(BaseModel):
    id: int
    route_id: int
    price: float
    cabin_class: str
    source: str
    scraped_at: datetime

    class Config:
        from_attributes = True


class FlightSearchRequest(BaseModel):
    query: str = Field(
        min_length=3,
        max_length=500,
        description="自然语言机票查询，例如：9 月 10 日北京到东京，单程经济舱",
    )

    @field_validator("query")
    @classmethod
    def normalize_query(cls, value: str) -> str:
        return " ".join(value.split())


class FlightSearchCriteria(BaseModel):
    departure_iata: str = Field(min_length=3, max_length=3)
    arrival_iata: str = Field(min_length=3, max_length=3)
    departure_date: date
    return_date: date | None = None
    adults: int = Field(default=1, ge=1, le=9)
    cabin_class: str = "economy"
    currency: str = Field(default="CNY", min_length=3, max_length=3)
    require_total_with_fees: bool = False

    @field_validator("departure_iata", "arrival_iata", "currency")
    @classmethod
    def uppercase_code(cls, value: str) -> str:
        return value.upper()


class FlightOffer(BaseModel):
    airline: str = "未知"
    flight_number: str | None = None
    departure: str
    arrival: str
    departure_time: str | None = None
    arrival_time: str | None = None
    price: float | None = Field(default=None, ge=0)
    currency: str = "CNY"
    cabin_class: str = "经济舱"
    source_title: str
    source_url: HttpUrl
    evidence: str = Field(description="来源页面中支持该价格的简短摘要，不得编造")
    includes_airport_and_fuel_fees: bool = Field(default=False, description="来源明确证明往返总价包含两个方向所有航段的机建和燃油费")
    outbound_date: date | None = None
    return_date: date | None = None
    return_departure_iata: str | None = Field(default=None, description="返程的出发机场三字码")


class FlightSearchResult(BaseModel):
    summary: str
    offers: list[FlightOffer] = Field(default_factory=list)
    searched_at: datetime = Field(default_factory=datetime.now)
    warning: str = "网页搜索参考价，可能含缓存或起售价；实际价格和余票以预订页面为准。"
    provider: str = "tavily"


class PriceTrendPoint(BaseModel):
    searched_at: datetime
    min_price: float
    offer_count: int
    search_run_id: int


class PriceTrendSeries(BaseModel):
    departure: str
    arrival: str
    currency: str
    route_id: int | None = None
    departure_date: date | None = None
    return_date: date | None = None
    points: list[PriceTrendPoint]


class PriceTrendResponse(BaseModel):
    series: list[PriceTrendSeries]
    total_points: int
    note: str
