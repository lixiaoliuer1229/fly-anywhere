"""Run Fliggy's official FlyAI client for the weekly Chengdu trip."""
import json
import os
import re
import subprocess
from datetime import datetime
from urllib.parse import urlsplit

from app.config import settings
from app.schemas import FlightOffer, FlightSearchResult
from app.services.route_policy import CHENGDU_AIRPORTS

PROVIDER = "flyai"
AIRPORT_NAMES = {"TFU": "成都天府", "CTU": "成都双流"}


def _parse_offer(item, departure_date, return_date):
    try:
        outbound, inbound = [journey["segments"] for journey in item["journeys"]]
        if not outbound or not inbound:
            return None
        if (outbound[0]["depStationCode"] != "KHN"
                or outbound[-1]["arrStationCode"] not in CHENGDU_AIRPORTS
                or inbound[0]["depStationCode"] not in CHENGDU_AIRPORTS
                or inbound[-1]["arrStationCode"] != "KHN"):
            return None
        if any(segment["seatClassName"] != "经济舱" for segment in outbound + inbound):
            return None
        if (datetime.fromisoformat(outbound[0]["depDateTime"]).date() != departure_date
                or datetime.fromisoformat(inbound[0]["depDateTime"]).date() != return_date):
            return None
        # The live CLI response uses ticketPrice. The public example uses adultPrice.
        raw_price = str(item.get("ticketPrice", item.get("adultPrice", ""))).strip()
        price = re.fullmatch(r"[¥￥]?\s*([0-9]{1,8}(?:\.[0-9]{1,2})?)", raw_price.replace(",", ""))
        if not price or not float(price[1]):
            return None
        url = item["jumpUrl"]
        parts = urlsplit(url)
        host = parts.hostname or ""
        if (parts.scheme != "https" or parts.username or parts.password
                or not any(host == domain or host.endswith("." + domain) for domain in ("feizhu.com", "fliggy.com", "alitrip.com"))):
            return None
        segments = outbound + inbound
        numbers = " / ".join(segment["marketingTransportNo"] for segment in segments)
        airlines = " / ".join(dict.fromkeys(segment["marketingTransportName"] for segment in segments))
        return FlightOffer(
            airline=airlines[:100], flight_number=numbers[:120],
            departure="KHN", arrival=outbound[-1]["arrStationCode"],
            departure_time=outbound[0]["depDateTime"],
            arrival_time=outbound[-1]["arrDateTime"],
            price=float(price[1]), currency="CNY", cabin_class="economy",
            source_title="飞猪 FlyAI", source_url=url,
            evidence=(f"去程到{AIRPORT_NAMES[outbound[-1]['arrStationCode']]} · "
                      f"返程从{AIRPORT_NAMES[inbound[0]['depStationCode']]}出发"),
            outbound_date=departure_date, return_date=return_date,
            return_departure_iata=inbound[0]["depStationCode"],
        )
    except (KeyError, ValueError, TypeError, AttributeError):
        return None


def search_weekend_fare(departure_date, return_date):
    warning = "FlyAI 本轮未返回符合日期的南昌往返成都经济舱报价。"
    command = [
        "flyai", "search-flight", "--origin", "南昌", "--destination", "成都",
        "--dep-date", departure_date.isoformat(), "--back-date", return_date.isoformat(),
        "--seat-class-name", "经济舱", "--sort-type", "3",
    ]
    env = {"PATH": os.environ.get("PATH", os.defpath)}
    if settings.FLYAI_API_KEY:
        env["FLYAI_API_KEY"] = settings.FLYAI_API_KEY
    try:
        response = subprocess.run(command, env=env, capture_output=True, timeout=45, check=True)
        payload = json.loads(response.stdout)
        if payload.get("status") == 0:
            items = (payload.get("data") or {}).get("itemList") or []
            offers = [_parse_offer(item, departure_date, return_date) for item in items]
            best = min((offer for offer in offers if offer is not None),
                       key=lambda offer: offer.price, default=None)
            if best:
                return FlightSearchResult(
                    provider=PROVIDER, summary="已取得 FlyAI 往返参考票价。",
                    warning="机建和燃油费以飞猪结算页为准。", offers=[best],
                )
        elif payload.get("status") != 1 or "暂无票源" not in str(payload.get("message", "")):
            warning = "FlyAI 查询未成功，请检查服务或调用额度。"
    except FileNotFoundError:
        warning = "服务器未安装 FlyAI 查询工具。"
    except (subprocess.SubprocessError, OSError, ValueError, AttributeError, TypeError):
        warning = "FlyAI 查询未成功，请检查服务或调用额度。"
    return FlightSearchResult(provider=PROVIDER, summary=warning, warning=warning)
