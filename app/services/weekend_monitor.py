"""Search Saturday through Thursday for the next Friday–Sunday trip."""
from datetime import timedelta

from app.models import Route

SCHEDULE = "nanchang_chengdu_weekend"
RECIPIENT = "lcw.1994@qq.com"


def prepare_routes(db, today):
    days_to_friday = (4 - today.weekday()) % 7
    friday = today + timedelta(days=days_to_friday)
    sunday = friday + timedelta(days=2)
    existing = db.query(Route).filter_by(monitor_schedule=SCHEDULE).all()
    for route in existing:
        route.enabled = (days_to_friday > 0 and route.departure_date == friday
                         and route.return_date == sunday)
        route.report_recipient = RECIPIENT
    if days_to_friday:
        for airport in ("TFU", "CTU"):
            route = next((r for r in existing if r.departure_city == "KHN"
                          and r.arrival_city == airport and r.departure_date == friday
                          and r.return_date == sunday), None)
            if route is None:
                db.add(Route(departure_city="KHN", arrival_city=airport,
                             departure_date=friday, return_date=sunday, trip_type="round_trip",
                             adults=1, cabin_class="economy", currency="CNY", enabled=True,
                             report_recipient=RECIPIENT, monitor_schedule=SCHEDULE))
    db.commit()
