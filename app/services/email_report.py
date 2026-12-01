"""Send one history report after each scheduled fetch, using authenticated TLS SMTP."""
from datetime import datetime, timedelta, timezone
from email.message import EmailMessage
from io import BytesIO
from html import escape
from pathlib import Path
from email.utils import make_msgid, getaddresses
from urllib.parse import urlsplit
import smtplib
import ssl

from sqlalchemy import func

from app.config import settings
from app.models import FlightOffer, SearchRun, ExchangeRate
from app.services.exchange_rates import MONITORED_QUOTES
from app.services.route_policy import is_excluded_from_monitoring
from app.services import weekend_monitor

CURRENCY_NAMES = {"JPY": "日元", "CAD": "加元", "AUD": "澳元"}
AUD_RECIPIENTS = frozenset({"lcw.1994@qq.com", "514546454@qq.com"})


def price_history(db, route_id):
    """Each point is a run's minimum observed CNY price."""
    return (db.query(SearchRun.started_at, FlightOffer.currency,
                     func.min(FlightOffer.price).label("price"))
            .join(FlightOffer, FlightOffer.search_run_id == SearchRun.id)
            .filter(SearchRun.route_id == route_id, SearchRun.status == "completed",
                    SearchRun.started_at >= datetime.now() - timedelta(days=90),
                    FlightOffer.price.isnot(None), FlightOffer.currency == "CNY")
            .group_by(SearchRun.id, SearchRun.started_at, FlightOffer.currency)
            .order_by(SearchRun.started_at).all())


def render_chart(series, *, citywide=False):
    # Each series uses the minimum CNY price from its own searches.
    from matplotlib.figure import Figure
    from matplotlib.backends.backend_agg import FigureCanvasAgg
    from matplotlib.dates import AutoDateLocator, DateFormatter
    from matplotlib.font_manager import FontProperties
    from matplotlib.text import Text

    font = FontProperties(fname=str(Path(__file__).resolve().parents[1] / "assets/fonts/NotoSansSC-Regular.otf"))
    route = series[0][0]
    fig = Figure(figsize=(10, 3.8), layout="constrained")
    FigureCanvasAgg(fig)
    ax = fig.subplots()
    compared = len(series) > 1
    dates_label = f"去程：{route.departure_date}"
    if not compared and route.return_date:
        dates_label += f"　返程：{route.return_date}"
    label = "南昌昌北 → 成都" if citywide else route_label(route)
    fig.suptitle(f"{label}价格走势\n{dates_label}", fontsize=16)

    colors = ("#2563eb", "#c2410c", "#0f766e", "#7e22ce")
    dates = []
    for index, (itinerary, rows) in enumerate(series):
        points = [row for row in rows if row.currency == "CNY"]
        observed_at = [point.started_at for point in points]
        dates.extend(observed_at)
        label = f"返程 {itinerary.return_date}" if itinerary.return_date else "单程"
        if not points:
            label += "（暂无报价）"
        color = colors[index % len(colors)]
        ax.plot(observed_at, [float(point.price) for point in points],
                marker=("o", "s")[index % 2], linestyle="-", color=color, label=label)
        for point_index, point in enumerate(points):
            price = f"{point.price:,.2f}".rstrip("0").rstrip(".")
            above = (index + point_index) % 2 == 0
            ax.annotate(price, (point.started_at, float(point.price)),
                        xytext=(0, 10 if above else -12), textcoords="offset points",
                        ha="center", va="bottom" if above else "top", fontsize=9,
                        color=color, annotation_clip=False,
                        bbox=dict(facecolor="white", edgecolor="none", alpha=.85, pad=1))

    if compared:
        ax.legend(loc="upper left", fontsize=9)
    if dates:
        ax.margins(y=.18)
        frequency = "每日双机场最低参考价" if citywide else "每次查询的最低参考价"
        ax.set_title(f"近 90 天{frequency} · 共 {len(dates)} 个观测点", fontsize=10)
        ax.set_ylabel("价格（人民币元）")
        ax.set_xlabel("查询时间")
        padding = max(timedelta(hours=12), (max(dates) - min(dates)) / 20)
        ax.set_xlim(min(dates) - padding, max(dates) + padding)
        ax.xaxis.set_major_locator(AutoDateLocator())
        ax.xaxis.set_major_formatter(DateFormatter("%m月%d日\n%H:%M"))
        ax.grid(axis="y", color="#e5e7eb")
        ax.spines[["top", "right"]].set_visible(False)
    else:
        ax.text(.5, .5, "最近 90 天暂无有效人民币报价", ha="center", transform=ax.transAxes)
        ax.set_axis_off()
    for text in fig.findobj(Text):
        size = text.get_fontsize()
        text.set_fontproperties(font)
        text.set_fontsize(size)
    output = BytesIO()
    fig.savefig(output, format="png", dpi=150)
    return output.getvalue()


def exchange_history(db, quote="JPY"):
    return (db.query(ExchangeRate).filter(
        ExchangeRate.base == "CNY", ExchangeRate.quote == quote,
        ExchangeRate.rate_date >= (datetime.now(timezone.utc) - timedelta(days=90)).date())
        .order_by(ExchangeRate.rate_date).all())


def render_exchange_chart(rows, quote="JPY"):
    currency_name = CURRENCY_NAMES[quote]
    from matplotlib.figure import Figure
    from matplotlib.backends.backend_agg import FigureCanvasAgg
    from matplotlib.dates import DayLocator, DateFormatter
    from matplotlib.font_manager import FontProperties
    from matplotlib.text import Text

    font = FontProperties(fname=str(Path(__file__).resolve().parents[1] / "assets/fonts/NotoSansSC-Regular.otf"))
    fig = Figure(figsize=(10, 3.8), layout="constrained")
    FigureCanvasAgg(fig)
    ax = fig.subplots()
    ax.set_title(f"人民币 / {currency_name} · 最近 90 天参考汇率走势")
    if rows:
        dates = [datetime.combine(row.rate_date, datetime.min.time()) for row in rows]
        ax.plot(dates, [float(row.rate) for row in rows], marker="o", color="#2563eb")
        for index, (observed_at, row) in enumerate(zip(dates, rows)):
            above = index % 2 == 0
            ax.annotate(f"{row.rate:.4f}", (observed_at, float(row.rate)),
                        xytext=(0, 10 if above else -12), textcoords="offset points",
                        ha="center", va="bottom" if above else "top", fontsize=9,
                        color="#1d4ed8", annotation_clip=False,
                        bbox=dict(facecolor="white", edgecolor="none", alpha=.85, pad=1))
        ax.margins(y=.18)
        padding = max(timedelta(hours=12), (max(dates) - min(dates)) / 20)
        ax.set_xlim(min(dates) - padding, max(dates) + padding)
        ax.xaxis.set_major_locator(DayLocator(interval=max(1, ((max(dates) - min(dates)).days + 6) // 7)))
        ax.xaxis.set_major_formatter(DateFormatter("%m月%d日"))
        ax.set_xlabel("来源报价日期")
        ax.set_ylabel(f"{currency_name} / 1 人民币")
        ax.grid(axis="y", color="#e5e7eb")
        ax.spines[["top", "right"]].set_visible(False)
    else:
        ax.text(.5, .5, "最近 90 天暂无汇率记录", ha="center", transform=ax.transAxes)
        ax.set_axis_off()
    for text in fig.findobj(Text):
        size = text.get_fontsize()
        text.set_fontproperties(font)
        text.set_fontsize(size)
    output = BytesIO()
    fig.savefig(output, format="png", dpi=150)
    return output.getvalue()


def route_label(route):
    cities = {"KHN": "南昌昌北", "CTU": "成都双流", "TFU": "成都天府", "YVR": "温哥华", "OSL": "奥斯陆", "LHR": "伦敦希思罗", "MIL": "米兰", "PVG": "上海浦东", "FCO": "罗马 Fiumicino", "BNE": "布里斯班", "CNS": "凯恩斯"}
    return f"{cities.get(route.departure_city, route.departure_city)} → {cities.get(route.arrival_city, route.arrival_city)}"


def weekend_lowest_prices(db, routes):
    """Return each day's best eligible offer and the date of the latest search."""
    runs = db.query(SearchRun).filter(
        SearchRun.route_id.in_([route.id for route in routes]),
        SearchRun.started_at >= datetime.now() - timedelta(days=90),
    )
    latest = runs.order_by(SearchRun.started_at.desc()).first()
    rows = (runs.join(FlightOffer, FlightOffer.search_run_id == SearchRun.id)
            .with_entities(SearchRun.started_at, FlightOffer.price, FlightOffer.currency,
                           FlightOffer.arrival, FlightOffer.airline, FlightOffer.source_url,
                           FlightOffer.flight_number, SearchRun.provider)
            .filter(SearchRun.status == "completed", FlightOffer.currency == "CNY",
                    FlightOffer.price > 0, FlightOffer.is_starting_price.is_(False))
            .order_by(SearchRun.started_at, FlightOffer.id).all())
    # The two searches run together and store timestamps on the same clock.
    best = {}
    for row in rows:
        day = row.started_at.date()
        if day not in best or row.price < best[day].price:
            best[day] = row
    return list(best.values()), latest


def build_report(db, routes, exchange_status=None, *, recipient=None, include_exchange=True, exchange_quotes=None):
    message = EmailMessage()
    title = "机票与汇率走势日报" if include_exchange else "机票走势日报"
    message["Subject"] = f"{title} · {datetime.now():%Y-%m-%d}"
    message["From"] = settings.SMTP_FROM or settings.SMTP_USERNAME
    message["To"] = settings.EMAIL_TO if recipient is None else recipient
    addresses = {address.lower() for _, address in getaddresses([message["To"]]) if address}
    allow_aud = bool(addresses) and addresses.issubset(AUD_RECIPIENTS)
    introduction = "以下仅展示最近 90 天已保存的人民币机票参考报价。每个点表示一次成功查询的人民币最低价（含起售价），连线仅连接观测点，不代表期间连续报价。实际价格以预订页面为准。"
    lines = [title, introduction]
    sections = []
    images = []
    statuses = {"completed": "已完成", "failed": "失败", "running": "查询中"}
    groups = {}
    for route in routes:
        if getattr(route, "monitor_schedule", None) == weekend_monitor.SCHEDULE:
            if addresses != {weekend_monitor.RECIPIENT}:
                continue
            key = (weekend_monitor.SCHEDULE, route.departure_date, route.return_date)
        else:
            key = (route.departure_city.strip().upper(), route.arrival_city.strip().upper(), route.departure_date)
        groups.setdefault(key, []).append(route)
    for key, options in groups.items():
        options.sort(key=lambda route: (route.return_date is None, route.return_date))
        route = options[0]
        if key[0] == weekend_monitor.SCHEDULE:
            heading = f"南昌昌北 → 成都（去程 {route.departure_date} · 返程 {route.return_date}）"
            text = "本轮未取得可确认含机建和燃油费的往返总价。"
            detail = escape(text)
            rows, latest = weekend_lowest_prices(db, options)
            if rows and latest and rows[-1].started_at.date() == latest.started_at.date():
                lowest = rows[-1]
                airport = {"TFU": "成都天府", "CTU": "成都双流"}.get(lowest.arrival, lowest.arrival)
                text = f"当日查到的最低价 ¥{lowest.price:,.2f}（含机建、燃油费） · 去程到{airport} · {lowest.airline}"
                if lowest.provider == "fliggy_domestic":
                    text += f" · 航班 {lowest.flight_number} · 飞猪报价，去返两张票需分别购买"
                detail = escape(text)
                if urlsplit(lowest.source_url).scheme in {"http", "https"}:
                    detail += f' · <a href="{escape(lowest.source_url)}">查看报价来源</a>'
            elif route.departure_date and route.return_date:
                search_url = (
                    f"https://www.tianxun.com/transport/flights/khn/cctu/"
                    f"{route.departure_date:%y%m%d}/{route.return_date:%y%m%d}/"
                    "?adultsv2=1&cabinclass=economy&currency=CNY"
                )
                detail += f' · <a href="{escape(search_url)}">在天巡查看成都任一机场</a>'
            lines.extend([heading, text])
            section = f'<h2 style="font-size:18px;margin-top:28px">{escape(heading)}</h2><p>{detail}</p>'
            if rows:
                cid = make_msgid(domain="fly-anywhere.local")
                images.append((cid, render_chart([(route, rows)], citywide=True)))
                section += (f'<img src="cid:{cid[1:-1]}" alt="南昌往返成都最低价走势" '
                            'style="display:block;width:100%;max-width:900px;height:auto;border:0">')
            sections.append(section)
            continue
        heading = f"{route_label(route)}（去程 {route.departure_date}）"
        lines.append(heading)
        details = []
        series = []
        for itinerary in options:
            latest = (db.query(SearchRun).filter(SearchRun.route_id == itinerary.id)
                      .order_by(SearchRun.started_at.desc()).first())
            label = f"返程 {itinerary.return_date}" if itinerary.return_date else "单程"
            status = (f"最近查询：{latest.started_at}，状态：{statuses.get(latest.status, latest.status)}"
                      if latest else "暂无查询记录")
            detail = f"{label} · {status}"
            if latest and latest.warning:
                detail += f" · 提示：{latest.warning}"
            lines.append(detail)
            details.append(f'<p style="color:#555">{escape(detail)}</p>')
            series.append((itinerary, price_history(db, itinerary.id)))
        cid = make_msgid(domain="fly-anywhere.local")
        images.append((cid, render_chart(series)))
        sections.append(f'<h2 style="font-size:18px;margin-top:28px">{escape(heading)}</h2>'
                        + "".join(details)
                        + f'<img src="cid:{cid[1:-1]}" alt="{escape(heading)}价格走势图" '
                        'style="display:block;width:100%;max-width:900px;height:auto;border:0">')
    if include_exchange:
        for quote in (MONITORED_QUOTES if exchange_quotes is None else exchange_quotes):
            if quote == "AUD" and not allow_aud:
                continue
            currency_name = CURRENCY_NAMES[quote]
            pair_status = exchange_status.get(quote) if isinstance(exchange_status, dict) else exchange_status
            rows = exchange_history(db, quote)
            latest_rate = (db.query(ExchangeRate).filter(ExchangeRate.base == "CNY", ExchangeRate.quote == quote)
                           .order_by(ExchangeRate.rate_date.desc()).first())
            fx_summary = (f"1 人民币 = {latest_rate.rate:.4f} {currency_name}；100 {currency_name} = {100 / latest_rate.rate:.4f} 人民币。"
                          f"报价日期：{latest_rate.rate_date}；最近获取：{latest_rate.fetched_at} UTC。"
                          if latest_rate else "暂无汇率记录。")
            fx_status = {"unavailable": "北京时间当天汇率尚未发布，以下为已保存历史数据，并非当天行情。", True: "本轮已获取北京时间当天参考汇率。", False: "本轮汇率获取失败，以下为已保存历史数据。"}.get(pair_status, "以下为已保存汇率数据。")
            fx_note = "数据来源：Frankfurter。每日参考汇率，非银行实时兑换价；节假日可能沿用最近报价，曲线按来源报价日期绘制。"
            lines.extend([f"人民币 / {currency_name}汇率", fx_status, fx_summary, fx_note])
            cid = make_msgid(domain="fly-anywhere.local")
            images.append((cid, render_exchange_chart(rows, quote)))
            sections.append(f'<h2 style="font-size:18px;margin-top:28px">人民币 / {currency_name}汇率</h2>'
                            f'<p>{escape(fx_status)}</p><p>{escape(fx_summary)}</p><p>{escape(fx_note)}</p>'
                            f'<img src="cid:{cid[1:-1]}" alt="人民币兑{currency_name}近90天参考汇率走势图" '
                            'style="display:block;width:100%;max-width:900px;height:auto;border:0">')
    message.set_content("\n".join(lines) + "\n请使用支持 HTML 的邮件客户端查看正文走势图。")
    message.add_alternative('<!doctype html><html lang="zh-CN"><body style="font-family:sans-serif;color:#222;margin:24px">'
                            f'<h1 style="font-size:24px">{escape(title)}</h1>'
                            f'<p style="line-height:1.7">{escape(introduction)}</p>'
                            + "".join(sections) + '</body></html>', subtype="html")
    html_part = message.get_payload()[-1]
    for cid, image in images:
        html_part.add_related(image, maintype="image", subtype="png", cid=cid, disposition="inline")
    return message


def send_price_report(db, routes, exchange_status=None, *, recipient=None, include_exchange=True, exchange_quotes=None):
    if not settings.EMAIL_ENABLED:
        return False
    destination = settings.EMAIL_TO if recipient is None else recipient
    if not all((destination, settings.SMTP_HOST, settings.SMTP_USERNAME, settings.SMTP_PASSWORD)):
        print("Email report skipped: configure EMAIL_TO, SMTP_HOST, SMTP_USERNAME and SMTP_PASSWORD.")
        return False
    addresses = [address for _, address in getaddresses([destination]) if address]
    aud_addresses = [address for address in addresses if address.lower() in AUD_RECIPIENTS]
    other_addresses = [address for address in addresses if address.lower() not in AUD_RECIPIENTS]
    if include_exchange and aud_addresses and other_addresses:
        results = [
            send_price_report(db, routes, exchange_status, recipient=",".join(group),
                              include_exchange=True, exchange_quotes=exchange_quotes)
            for group in (aud_addresses, other_addresses)
        ]
        return all(results)
    message = build_report(db, routes, exchange_status=exchange_status,
                           recipient=destination, include_exchange=include_exchange, exchange_quotes=exchange_quotes)
    context = ssl.create_default_context()
    if settings.SMTP_SSL:
        client = smtplib.SMTP_SSL(settings.SMTP_HOST, settings.SMTP_PORT, timeout=30, context=context)
    else:
        client = smtplib.SMTP(settings.SMTP_HOST, settings.SMTP_PORT, timeout=30)
    with client as smtp:
        if not settings.SMTP_SSL:
            smtp.starttls(context=context)
        smtp.login(settings.SMTP_USERNAME, settings.SMTP_PASSWORD)
        smtp.send_message(message)
    print("Price report accepted by SMTP server.")
    return True


def send_scheduled_reports(db, routes, exchange_status=None):
    """Merge routes shared by all default recipients into their existing report."""
    routes = [route for route in routes if not is_excluded_from_monitoring(route)]
    default_routes = []
    exclusive = {}
    default_recipients = [address for _, address in getaddresses([settings.EMAIL_TO]) if address]
    default_addresses = {address.lower() for address in default_recipients}
    for route in routes:
        if getattr(route, "monitor_schedule", None) == weekend_monitor.SCHEDULE:
            exclusive.setdefault(weekend_monitor.RECIPIENT, []).append(route)
            continue
        recipient = (getattr(route, "report_recipient", None) or "").strip()
        if recipient:
            addresses = [address for _, address in getaddresses([recipient]) if address]
            if default_addresses and default_addresses.issubset({address.lower() for address in addresses}):
                default_routes.append(route)
                addresses = [address for address in addresses if address.lower() not in default_addresses]
            if addresses:
                exclusive.setdefault(",".join(addresses), []).append(route)
        else:
            default_routes.append(route)
    weekend_recipient = weekend_monitor.RECIPIENT
    merge_weekend = (weekend_recipient in default_addresses and any(
        getattr(route, "monitor_schedule", None) == weekend_monitor.SCHEDULE for route in routes
    ))
    if merge_weekend:
        merged_routes = list(default_routes)
        deliveries = [(merged_routes, {"recipient": weekend_recipient})]
        other_defaults = [address for address in default_recipients if address.lower() != weekend_recipient]
        if other_defaults:
            deliveries.append((default_routes, {"recipient": ",".join(other_defaults)}))
    else:
        deliveries = [(default_routes, {})]
    exchange_addresses = {address.lower() for _, address in getaddresses([settings.EMAIL_EXCHANGE_RECIPIENTS]) if address}
    for recipient, items in exclusive.items():
        groups = {}
        for _, address in getaddresses([recipient]):
            if merge_weekend and address.lower() == weekend_recipient:
                merged_routes.extend(route for route in items if route not in merged_routes)
                continue
            groups.setdefault(address.lower() in exchange_addresses, []).append(address)
        for include_exchange, addresses in groups.items():
            options = {"recipient": ",".join(addresses), "include_exchange": include_exchange}
            if include_exchange:
                options["exchange_quotes"] = ("JPY",)
            deliveries.append((items, options))
    results = []
    for items, options in deliveries:
        try:
            results.append(send_price_report(db, items, exchange_status=exchange_status, **options))
        except Exception as exc:
            print(f"Email report failed ({type(exc).__name__}); other recipients will still be processed.")
            results.append(False)
    return results
