"""Monday–Thursday searches for this week's Friday–Sunday trip."""
from datetime import timedelta

from app.models import Route

SCHEDULE = "nanchang_chengdu_weekend"
RECIPIENT = "lcw.1994@qq.com"


def prepare_routes(db, today):
    friday = today + timedelta(days=4 - today.weekday())
    sunday = friday + timedelta(days=2)
    existing = db.query(Route).filter_by(monitor_schedule=SCHEDULE).all()
    for route in existing:
        route.enabled = (today.weekday() < 4 and route.departure_date == friday
                         and route.return_date == sunday)
        route.report_recipient = RECIPIENT
    if today.weekday() < 4:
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
