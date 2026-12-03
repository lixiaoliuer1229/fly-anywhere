import json
import unittest
from datetime import date
from subprocess import CompletedProcess, TimeoutExpired
from unittest.mock import patch

from app.services import flyai_flights


def segment(origin, destination, day, number):
    return {
        "depStationCode": origin,
        "arrStationCode": destination,
        "depDateTime": f"2026-12-{day} 08:00:00",
        "arrDateTime": f"2026-12-{day} 10:00:00",
        "seatClassName": "经济舱",
        "marketingTransportName": "江西航空",
        "marketingTransportNo": number,
    }


def fare(price, destination, inbound_airport, return_day="06"):
    return {
        "ticketPrice": price,
        "jumpUrl": "https://router.feizhu.com/multi/webview",
        "journeys": [
            {"segments": [segment("KHN", destination, "04", "RY1234")]},
            {"segments": [segment(inbound_airport, "KHN", return_day, "RY4321")]},
        ],
    }


class FlyAIFlightTests(unittest.TestCase):
    departure = date(2026, 12, 4)
    inbound = date(2026, 12, 6)

    def test_cheapest_complete_round_trip_across_chengdu_airports(self):
        one_way = fare("200", "TFU", "TFU")
        one_way["journeys"].pop()
        wrong_cabin = fare("300", "TFU", "CTU")
        wrong_cabin["journeys"][1]["segments"][0]["seatClassName"] = "公务舱"
        invalid_link = fare("400", "CTU", "CTU")
        invalid_link["jumpUrl"] = "https://feizhu.com.example.com/"
        items = [fare("1200", "TFU", "TFU"), fare("999", "CTU", "TFU"),
                 fare("100", "CTU", "CTU", return_day="07"), one_way, wrong_cabin, invalid_link]
        response = CompletedProcess([], 0, stdout=json.dumps({"status": 0, "data": {"itemList": items}}))
        with patch.object(flyai_flights.subprocess, "run", return_value=response) as run, \
             patch.object(flyai_flights.settings, "FLYAI_API_KEY", "test-flyai-key"):
            result = flyai_flights.search_weekend_fare(self.departure, self.inbound)
        self.assertEqual(result.provider, "flyai")
        offer, = result.offers
        self.assertEqual((offer.price, offer.arrival, offer.return_departure_iata), (999, "CTU", "TFU"))
        self.assertEqual(offer.flight_number, "RY1234 / RY4321")
        self.assertFalse(offer.includes_airport_and_fuel_fees)
        self.assertEqual(run.call_args.args[0], [
            "flyai", "search-flight", "--origin", "南昌", "--destination", "成都",
            "--dep-date", "2026-12-04", "--back-date", "2026-12-06",
            "--seat-class-name", "经济舱", "--sort-type", "3",
        ])
        self.assertEqual(run.call_args.kwargs["env"]["FLYAI_API_KEY"], "test-flyai-key")

    def test_no_supply_and_timeout_produce_different_warnings(self):
        response = CompletedProcess([], 0, stdout=json.dumps({"status": 1, "message": "本次查询范围内暂无票源"}))
        with patch.object(flyai_flights.subprocess, "run", side_effect=[response, TimeoutExpired("flyai", 45)]):
            empty = flyai_flights.search_weekend_fare(self.departure, self.inbound)
            unavailable = flyai_flights.search_weekend_fare(self.departure, self.inbound)
        self.assertEqual(empty.offers, [])
        self.assertEqual(unavailable.offers, [])
        self.assertIn("未返回符合日期", empty.warning)
        self.assertIn("查询未成功", unavailable.warning)
