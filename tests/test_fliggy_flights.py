import asyncio
import hmac
import json
import unittest
from datetime import date, datetime
from unittest.mock import AsyncMock, patch
from urllib.parse import parse_qsl

import httpx

from app.config import settings
from app.schemas import FlightSearchCriteria
from app.services import fliggy_flights
from app.services.flight_search_agent import search_flight_prices_by_criteria
from app.services.structured_flight_sources import FlightSourceError


class FliggyFlightsTests(unittest.TestCase):
    criteria = FlightSearchCriteria(
        departure_iata="KHN", arrival_iata="TFU",
        departure_date=date(2026, 12, 4), return_date=date(2026, 12, 6),
        require_total_with_fees=True,
    )

    def test_accepts_a_different_return_airport_and_adds_fees_for_both_legs(self):
        inputs = []

        def request_handler(request):
            params = dict(parse_qsl(request.content.decode()))
            signature = params.pop("sign")
            signed = "".join(key + params[key] for key in sorted(params))
            self.assertEqual(signature, hmac.new(b"secret", signed.encode(), "md5").hexdigest().upper())
            inputs.append((params["dep_city_code"], params["arr_city_code"], params["dep_date"]))
            outbound = params["dep_city_code"] == "KHN"
            origin = "KHN" if outbound else "TFU"
            destination = "TFU" if outbound else "KHN"
            travel_date = date.fromisoformat(params["dep_date"])
            departure = datetime(travel_date.year, travel_date.month, travel_date.day, 8, tzinfo=fliggy_flights.SHANGHAI)
            flight_meta, items = {}, []
            for number, fare, source, target, taxes in (
                ("RY6665" if outbound else "RY6666", 39000 if outbound else 47000, origin, destination, 2000),
                ("CA4532" if outbound else "CA4529", 10000,
                 "KHN" if outbound else "CTU", "CTU" if outbound else "KHN", 2000),
                ("EU6000", 20000, origin, destination, None),
                ("MU6000", 38000 if outbound else 46000, origin, destination, 9000),
            ):
                cities = (params["dep_city_code"], params["arr_city_code"])
                flight = dict(depAirportCode=source, arrAirportCode=target, flight=number,
                              stops=0, depTime=int(departure.timestamp() * 1000), fees=5000)
                if taxes is not None:
                    flight["taxes"] = taxes
                flight_meta["".join(cities) + number] = flight
                segment = dict(dep_city=cities[0], arr_city=cities[1], flight_no=number, segment_number="00",
                               cabin_class=2, stock_type=0)
                items.append(dict(trip_type=0, item_type=0, price=str(fare),
                                  segments={"at_n_search_segment_v_o": [segment]}))
            return httpx.Response(200, json={"trip_jipiao_nsearch_ow_search_response": {"result": {
                "flight_info_map": json.dumps(flight_meta), "items": {"at_n_search_item_v_o": items},
            }}})

        with patch.object(settings, "FLIGGY_APP_KEY", "app"), patch.object(settings, "FLIGGY_APP_SECRET", "secret"), \
             patch.object(fliggy_flights, "_ipv4_client",
                          side_effect=lambda **_: httpx.AsyncClient(transport=httpx.MockTransport(request_handler))):
            result = asyncio.run(search_flight_prices_by_criteria(self.criteria))
        self.assertCountEqual(inputs, [("KHN", "CTU", "2026-12-04"), ("CTU", "KHN", "2026-12-06")])
        self.assertEqual(result.provider, "fliggy_domestic")
        self.assertEqual(result.offers[0].price, 630)
        self.assertEqual(result.offers[0].flight_number, "RY6665 / CA4529")
        self.assertEqual(result.offers[0].return_departure_iata, "CTU")
        self.assertTrue(result.offers[0].includes_airport_and_fuel_fees)

    def test_missing_fliggy_quote_does_not_search_other_providers(self):
        with patch.object(settings, "FLIGGY_APP_KEY", "app"), patch.object(settings, "FLIGGY_APP_SECRET", "secret"), \
             patch("app.services.flight_search_agent.search_fliggy_round_trip",
                   new=AsyncMock(side_effect=FlightSourceError("缺少返程含费报价"))), \
             patch("app.services.flight_search_agent._search_with_tavily", new_callable=AsyncMock) as fallback:
            result = asyncio.run(search_flight_prices_by_criteria(self.criteria))
        fallback.assert_not_awaited()
        self.assertEqual(result.offers, [])
        self.assertEqual(result.provider, "fliggy_domestic")
        self.assertIn("缺少返程含费报价", result.warning)

    def test_missing_credentials_does_not_search_other_providers(self):
        with patch.object(settings, "FLIGGY_APP_KEY", ""), \
             patch("app.services.flight_search_agent._search_with_tavily", new_callable=AsyncMock) as fallback, \
             patch("app.services.flight_search_agent.search_fliggy_round_trip", new_callable=AsyncMock) as search:
            result = asyncio.run(search_flight_prices_by_criteria(self.criteria))
        fallback.assert_not_awaited()
        search.assert_not_awaited()
        self.assertEqual(result.offers, [])
        self.assertIn("尚未配置应用凭据", result.warning)
