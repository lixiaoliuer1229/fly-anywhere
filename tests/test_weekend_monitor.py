import unittest
from datetime import date, datetime, timedelta
from functools import partial
from unittest.mock import MagicMock, patch

from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from app.database import Base
from app.models import FlightOffer as StoredOffer, Route, SearchRun
from app.schemas import FlightOffer, FlightSearchResult
from app.services import email_report, scheduler, weekend_monitor


class WeekendMonitorTests(unittest.TestCase):
    def test_scheduler_queries_chengdu_once_and_stores_the_winning_airport(self):
        engine = create_engine("sqlite://")
        self.addCleanup(engine.dispose)
        Base.metadata.create_all(engine)
        result = FlightSearchResult(provider="flyai", summary="test", offers=[
            FlightOffer(departure="KHN", arrival="CTU", price=999,
                        source_title="飞猪 FlyAI", source_url="https://router.feizhu.com/fare",
                        evidence="去程到成都双流 · 返程从成都天府出发"),
        ])
        prepare = weekend_monitor.prepare_routes
        with patch.object(scheduler, "SessionLocal", partial(Session, engine)), \
             patch.object(weekend_monitor, "prepare_routes", side_effect=lambda db, _: prepare(db, date(2026, 12, 1))), \
             patch.object(scheduler, "search_weekend_fare", return_value=result) as flyai, \
             patch.object(email_report, "send_scheduled_reports") as send:
            scheduler.run_price_fetch()
        flyai.assert_called_once_with(date(2026, 12, 4), date(2026, 12, 6))
        send.assert_called_once()
        with Session(engine) as db:
            run = db.query(SearchRun).one()
            offer = db.query(StoredOffer).one()
            self.assertEqual((run.provider, run.route.arrival_city, run.status), ("flyai", "CTU", "completed"))
            self.assertEqual((offer.price, offer.arrival), (999, "CTU"))

    def test_report_shows_one_cheapest_price_across_both_airports(self):
        engine = create_engine("sqlite://")
        self.addCleanup(engine.dispose)
        Base.metadata.create_all(engine)
        yesterday = datetime.now().replace(hour=1, minute=30) - timedelta(days=1)
        today = yesterday + timedelta(days=1)
        with Session(engine) as db:
            weekend_monitor.prepare_routes(db, date(2026, 12, 1))
            routes = db.query(Route).all()
            for route in routes:
                prices = (1300, 1200) if route.arrival_city == "TFU" else (1250, 1600)
                for stamp, price in zip((yesterday, today), prices):
                    run = SearchRun(route=route, original_query="test", status="completed",
                                    provider="flyai", started_at=stamp)
                    airport = "成都天府" if route.arrival_city == "TFU" else "成都双流"
                    db.add(StoredOffer(search_run=run, airline="江西航空", flight_number="RY1234 / RY4321", departure="KHN",
                                       arrival=route.arrival_city, price=price, source_title="Test",
                                       source_url="https://router.feizhu.com/fare",
                                       evidence=f"去程到{airport} · 返程从成都双流出发"))
            old_run = SearchRun(route=routes[0], original_query="test", status="completed",
                                provider="fliggy_domestic", started_at=today)
            db.add(StoredOffer(search_run=old_run, departure="KHN", arrival="TFU", price=100,
                               source_title="Old source", source_url="https://example.com/old",
                               evidence="历史网页价格"))
            db.commit()
            with patch.object(email_report, "render_chart", return_value=b"png") as render:
                report = email_report.build_report(db, routes, recipient=weekend_monitor.RECIPIENT,
                                                   include_exchange=False)
            render.assert_called_once()
            self.assertEqual([row.price for row in render.call_args.args[0][0][1]], [1250, 1200])
            body = report.get_body(preferencelist=("html",)).get_content()
            self.assertIn("¥1,200.00", body)
            self.assertIn("去程到成都天府 · 返程从成都双流出发 · 江西航空", body)
            self.assertIn("机建和燃油费以飞猪结算页为准", body)
            self.assertIn("https://router.feizhu.com/fare", body)
            self.assertNotIn("1,600", body)
            self.assertEqual(body.count("南昌往返成都最低价走势"), 1)

    def test_schedule_column_migration(self):
        import importlib.util
        from pathlib import Path
        from alembic.migration import MigrationContext
        from alembic.operations import Operations
        from sqlalchemy import inspect, text
        path = Path(__file__).resolve().parents[1] / "migrations/versions/20261130_07_weekend_monitor.py"
        spec = importlib.util.spec_from_file_location("weekend_migration", path)
        migration = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(migration)
        engine = create_engine("sqlite://")
        self.addCleanup(engine.dispose)
        with engine.begin() as connection:
            connection.execute(text("CREATE TABLE routes (id INTEGER PRIMARY KEY)"))
            migration.op = Operations(MigrationContext.configure(connection))
            migration.upgrade()
            self.assertIn("monitor_schedule", [column["name"] for column in inspect(connection).get_columns("routes")])

    def test_weekly_rollover_and_weekdays(self):
        engine = create_engine("sqlite://")
        self.addCleanup(engine.dispose)
        Base.metadata.create_all(engine)
        with Session(engine) as db:
            weekend_monitor.prepare_routes(db, date(2026, 11, 30))
            routes = db.query(Route).all()
            self.assertEqual(len(routes), 2)
            self.assertTrue(all(r.departure_date == date(2026, 12, 4) and
                                r.return_date == date(2026, 12, 6) and r.enabled for r in routes))
            weekend_monitor.prepare_routes(db, date(2026, 12, 4))
            self.assertEqual(db.query(Route).filter_by(enabled=True).count(), 0)
            for day in (5, 6, 7, 8, 9, 10):
                weekend_monitor.prepare_routes(db, date(2026, 12, day))
                active = db.query(Route).filter_by(enabled=True).all()
                self.assertEqual(db.query(Route).count(), 4)
                self.assertEqual(len(active), 2)
                self.assertTrue(all(r.departure_date == date(2026, 12, 11) and
                                    r.return_date == date(2026, 12, 13) and
                                    r.report_recipient == weekend_monitor.RECIPIENT for r in active))

    def test_weekend_mail_joins_only_the_designated_recipients_daily_report(self):
        route = Route(departure_city="KHN", arrival_city="TFU",
                      monitor_schedule=weekend_monitor.SCHEDULE, report_recipient="other@example.com")
        daily = Route(departure_city="BNE", arrival_city="CNS")
        private = Route(departure_city="PVG", arrival_city="FCO",
                        report_recipient="lcw.1994@qq.com,other@example.com")
        with patch.object(email_report.settings, "EMAIL_TO", "lcw.1994@qq.com,514546454@qq.com"), \
             patch.object(email_report, "send_price_report", return_value=True) as send:
            email_report.send_scheduled_reports(MagicMock(), [daily, route, private])
        self.assertEqual(
            [(call.kwargs["recipient"], call.args[1]) for call in send.call_args_list],
            [("lcw.1994@qq.com", [daily, route, private]),
             ("514546454@qq.com", [daily]), ("other@example.com", [private])],
        )
        self.assertTrue(send.call_args_list[0].kwargs.get("include_exchange", True))

    def test_no_fare_report_names_flyai_without_other_provider_link(self):
        route = Route(id=1, departure_city="KHN", arrival_city="TFU",
                      departure_date=date(2026, 12, 4), return_date=date(2026, 12, 6),
                      monitor_schedule=weekend_monitor.SCHEDULE)
        with patch.object(email_report, "weekend_lowest_prices", return_value=([], None)):
            report = email_report.build_report(MagicMock(), [route], recipient=weekend_monitor.RECIPIENT,
                                               include_exchange=False)
        body = report.get_body(preferencelist=("html",)).get_content()
        self.assertIn("FlyAI 本轮未取得往返参考票价", body)
        self.assertNotIn("天巡", body)
