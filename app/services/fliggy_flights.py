"""Fliggy's TOP domestic one-way search, used to price each leg separately."""
import asyncio
import hmac
import json
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from zoneinfo import ZoneInfo

from app.config import settings
from app.schemas import FlightOffer, FlightSearchCriteria, FlightSearchResult
from app.services.route_policy import CHENGDU_AIRPORTS
from app.services.structured_flight_sources import FlightSourceError, _ipv4_client


FLIGGY_PROVIDER = "fliggy_domestic"
METHOD = "taobao.trip.jipiao.nsearch.ow.search"
GATEWAY = "https://eco.taobao.com/router/rest"
SHANGHAI = ZoneInfo("Asia/Shanghai")


def _signed_params(origin, destination, travel_date):
    # TOP takes city codes. The flight metadata identifies the actual airport.
    cities = {"TFU": "CTU"}
    params = {
        "method": METHOD,
        "app_key": settings.FLIGGY_APP_KEY,
        "timestamp": datetime.now(SHANGHAI).strftime("%Y-%m-%d %H:%M:%S"),
        "format": "json",
        "v": "2.0",
        "sign_method": "hmac",
        "dep_city_code": cities.get(origin, origin),
        "arr_city_code": cities.get(destination, destination),
        "dep_date": travel_date.isoformat(),
        "search_type": "outbound",
        "cabin_class": "1",
        "passenger_num": "1",
    }
    signing_input = "".join(key + value for key, value in sorted(params.items()))
    params["sign"] = hmac.new(settings.FLIGGY_APP_SECRET.encode(), signing_input.encode(), "md5").hexdigest().upper()
    return params


def _items(value, tag):
    if isinstance(value, dict):
        value = value.get(tag, [])
    return value if isinstance(value, list) else []


def _fen(value):
    amount = Decimal(str(value))
    if not amount.is_finite() or amount < 0 or amount != amount.to_integral_value():
        raise ValueError("Invalid amount in fen")
    return amount


def _best_leg(result, origin, destination, travel_date, *, origins=None):
    flights = result.get("flight_info_map", {})
    if isinstance(flights, str):
        flights = json.loads(flights)
    if not isinstance(flights, dict):
        return None

    best = None
    origins = origins or (origin,)
    for item in _items(result.get("items"), "at_n_search_item_v_o"):
        if not isinstance(item, dict) or str(item.get("trip_type")) != "0" or str(item.get("item_type")) != "0":
            continue
        segments = _items(item.get("segments"), "at_n_search_segment_v_o")
        if len(segments) != 1 or not isinstance(segments[0], dict):
            continue
        segment = segments[0]
        if (str(segment.get("segment_number")) != "00" or str(segment.get("cabin_class")) != "2"
                or str(segment.get("stock_type")) == "2"):
            continue
        if any(str(record.get("force_insure", False)).lower() not in {"false", "0"}
               for record in (item, segment)):
            continue

        number = segment.get("flight_no")
        key = f"{segment.get('dep_city')}{segment.get('arr_city')}{number}"
        flight = flights.get(key)
        if not isinstance(flight, dict):
            continue
        if (flight.get("depAirportCode") not in origins or flight.get("arrAirportCode") != destination
                or flight.get("flight") != number or str(flight.get("stops")) != "0"):
            continue
        try:
            departure = datetime.fromtimestamp(int(flight["depTime"]) / 1000, SHANGHAI)
            if departure.date() != travel_date:
                continue
            fare = _fen(item["price"])
            if fare <= 0:
                continue
            # Keep both fields explicit. Missing tax data cannot be treated as zero.
            fees = _fen(flight["fees"]) + _fen(flight["taxes"])
        except (KeyError, ValueError, InvalidOperation, TypeError, OverflowError, OSError):
            continue
        total = fare + fees
        if best is None or total < best[0]:
            best = (total, number, departure, flight["depAirportCode"])
    return best


async def _check_leg(client, origin: str, destination: str, travel_date: date, *, origins=None):
    response = await client.post(GATEWAY, data=_signed_params(origin, destination, travel_date))
    if response.status_code >= 400:
        raise FlightSourceError(f"飞猪 HTTP {response.status_code}")
    try:
        data = response.json()
        result = data["trip_jipiao_nsearch_ow_search_response"]["result"]
        best = _best_leg(result, origin, destination, travel_date, origins=origins)
    except (KeyError, ValueError, AttributeError, TypeError) as exc:
        raise FlightSourceError("飞猪接口未返回可读取的航班数据，请检查权限和响应") from exc
    if best is None:
        raise FlightSourceError(f"飞猪在 {travel_date} 未返回 {origin} → {destination} 的有效含费直飞报价")
    return best


async def search_fliggy_round_trip(criteria: FlightSearchCriteria) -> FlightSearchResult:
    if (not criteria.return_date or criteria.adults != 1 or criteria.cabin_class != "economy"
            or criteria.currency != "CNY" or criteria.departure_iata != "KHN"
            or criteria.arrival_iata not in CHENGDU_AIRPORTS):
        raise FlightSourceError("飞猪监控仅支持南昌往返成都的 1 名成人、人民币经济舱报价")
    async with _ipv4_client(timeout=20) as client:
        direction_results = await asyncio.gather(
            _check_leg(client, criteria.departure_iata, criteria.arrival_iata, criteria.departure_date),
            _check_leg(client, "CTU", criteria.departure_iata, criteria.return_date, origins=CHENGDU_AIRPORTS),
            return_exceptions=True,
        )
    for result in direction_results:
        if isinstance(result, BaseException):
            raise result
    outbound, inbound = direction_results
    outbound_price, inbound_price = outbound[0] / 100, inbound[0] / 100
    return FlightSearchResult(
        provider=FLIGGY_PROVIDER,
        summary="飞猪两张单程票分别报价，往返金额为两程含费价格之和。",
        warning="飞猪直飞组合，去返两张票需分别购买。以结算页的机建、燃油费和实际支付金额为准。",
        offers=[FlightOffer(
            airline=" / ".join(dict.fromkeys(number[:2] for number in (outbound[1], inbound[1]))),
            flight_number=f"{outbound[1]} / {inbound[1]}",
            departure=criteria.departure_iata,
            arrival=criteria.arrival_iata,
            departure_time=outbound[2].isoformat(),
            price=float(outbound_price + inbound_price),
            currency="CNY",
            cabin_class="economy",
            source_title="飞猪国内机票",
            source_url="https://www.fliggy.com/",
            evidence=(f"飞猪两张单程票含机建燃油合计，"
                      f"去程 {outbound[1]} {criteria.departure_iata} → {criteria.arrival_iata} ¥{outbound_price:.2f}，"
                      f"返程 {inbound[1]} {inbound[3]} → {criteria.departure_iata} ¥{inbound_price:.2f}，需分别购买。"),
            includes_airport_and_fuel_fees=True,
            outbound_date=criteria.departure_date,
            return_date=criteria.return_date,
            return_departure_iata=inbound[3],
        )],
    )
