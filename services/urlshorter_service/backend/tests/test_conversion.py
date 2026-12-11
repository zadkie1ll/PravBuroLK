import csv
import io
import unittest
from datetime import datetime, timedelta, timezone
from uuid import uuid4
from unittest.mock import patch

from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from app.auth import require_staff
from app.config import settings
from app.db import Base, get_db
from app.main import app
from app.models import BotStartEvent, BotStartTracking, MarketingClick, MarketingLink, UtmSource, UtmMedium, BotBlock


class ConversionTests(unittest.TestCase):
    def setUp(self):
        self.engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
        Base.metadata.create_all(self.engine)
        self.db = Session(self.engine, autoflush=False)
        app.dependency_overrides[get_db] = lambda: self.db
        app.dependency_overrides[require_staff] = lambda: {"is_staff": True}
        self.client = TestClient(app)
        self.secret = patch.object(settings, "marketing_events_token", "test-secret"); self.secret.start()
        self.bot = patch.object(settings, "marketing_bot_id", 123); self.bot.start()
        self.now = datetime.now(timezone.utc)
        self.since = self.now - timedelta(days=30)
        self.source = UtmSource(code="youtube-stas")
        self.medium = UtmMedium(code="organic")
        self.db.add_all([self.source, self.medium]); self.db.commit()
        self.link = self.make_link("first", "bio")
        self.visitor = str(uuid4())

    def tearDown(self):
        self.client.close(); app.dependency_overrides.clear()
        self.db.close(); self.engine.dispose()
        self.secret.stop(); self.bot.stop()

    def make_link(self, source, campaign):
        link = MarketingLink(source=source, link_type="bot", destination="https://t.me/pravburohelpBot",
            utm_source_id=self.source.id, utm_medium_id=self.medium.id, utm_campaign=campaign,
            utm_content="", utm_term="")
        self.db.add(link); self.db.commit(); return link

    def send(self, events=(), **kw):
        body = {"bot_id": 123, "tracking_since": self.since.isoformat(), "sent_at": self.now.isoformat(),
                "pending_events": len(events), "events": list(events), **kw}
        return self.client.post("/go/bot-events", json=body, headers={"Authorization": "Bearer test-secret"})

    def click(self, link=None, ago=0, tracked=True, preview=False):
        click = MarketingClick(link_id=(link or self.link).id, tracking_token=uuid4().hex if tracked else None,
            is_bot_preview=preview, clicked_at=self.now-timedelta(days=ago))
        self.db.add(click); self.db.commit(); return click

    def event(self, click=None, new=False, at=None, visitor=None):
        return {"id": str(uuid4()), "bot_id": 123, "visitor_key": visitor or self.visitor,
            "occurred_at": (at or self.now).isoformat(), "raw_payload": "click_"+click.tracking_token if click else "start_youtube-stas_organic_bio",
            "attribution": {"utm_source": "youtube-stas", "utm_campaign": "bio"}, "is_new_user": new}

    def stats(self, **params):
        response = self.client.get("/api/marketing/stats", params=params)
        self.assertEqual(response.status_code, 200, response.text); return response.json()

    def test_auth_and_configuration(self):
        response = self.client.post("/go/bot-events", json={})
        self.assertEqual(response.status_code, 401)
        with patch.object(settings, "marketing_events_token", ""):
            self.assertEqual(self.send().status_code, 503)
        self.assertEqual(self.db.query(BotStartEvent).count(), 0)
        self.assertEqual(self.send(bot_id=456).status_code, 422)

    def test_redirect_waits_for_bot_and_reuses_click_token(self):
        response = self.client.get("/go?source=first", follow_redirects=False)
        self.assertIn("start=start_youtube-stas_organic_bio", response.headers["location"])
        self.assertEqual(self.send().status_code, 200)
        # Different UA avoids reusing the pre-activation untracked click.
        first = self.client.get("/go?source=first", headers={"User-Agent": "human"}, follow_redirects=False)
        repeat = self.client.get("/go?source=first", headers={"User-Agent": "human"}, follow_redirects=False)
        self.assertEqual(first.headers["location"], repeat.headers["location"])
        token = first.headers["location"].split("click_")[1]
        self.assertEqual(len(token), 32)
        self.assertEqual(first.headers["cache-control"], "no-store")
        metadata = self.client.get("/go/bot-metadata/click/"+token).json()
        self.assertEqual(metadata["utm_source"], "youtube-stas")
        self.assertNotIn("visitor_key", metadata); self.assertNotIn("ip_address", metadata)
        self.assertEqual(self.db.query(MarketingClick).count(), 2)

    def test_idempotent_ingestion_and_repeated_start_do_not_inflate_conversion(self):
        click = self.click(); self.click(); self.click(tracked=False)
        event = self.event(click, new=True)
        response = self.send([event, event]); self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(self.send([event]).status_code, 200)
        self.assertEqual(self.send([self.event(click)]).status_code, 200)
        self.assertEqual(self.db.query(BotStartEvent).count(), 2)
        data = self.stats(); row = data["rows"][0]
        self.assertEqual((row["clicks"], row["tracked_clicks"], row["converted_clicks"]), (3, 2, 1))
        self.assertEqual((row["starts"], row["unique_users"], row["new_users"], row["returning_users"]), (2,1,1,0))
        self.assertEqual(row["conversion_percent"], 50)
        self.assertEqual(data["totals"]["conversion_percent"], 50)

    def test_returning_user_and_totals_deduplicate_across_creatives(self):
        other = self.make_link("second", "video")
        events = [self.event(self.click()), self.event(self.click(other))]
        self.assertEqual(self.send(events).status_code, 200)
        data = self.stats()
        self.assertEqual(sum(r["returning_users"] for r in data["rows"]), 2)
        self.assertEqual(data["totals"]["returning_users"], 1)
        grouped = self.stats(group_by="utm_source")
        self.assertEqual(grouped["rows"][0]["unique_users"], 1)
        self.assertEqual(grouped["rows"][0]["conversion_percent"], 100)
        self.assertEqual(self.stats(utm_campaign="video")["total_clicks"], 1)

    def test_click_cohort_includes_later_start_but_excludes_after_window(self):
        click = self.click(ago=3)
        old = self.click(ago=9)
        self.assertEqual(self.send([self.event(click), self.event(old)]).status_code, 200)
        day = (self.now-timedelta(days=3)).astimezone(timezone(timedelta(hours=3))).date().isoformat()
        row = self.stats(click_from=day, click_to=day)["rows"][0]
        self.assertEqual(row["converted_clicks"], 1)
        self.assertEqual(self.stats()["totals"]["converted_clicks"], 1)

    def test_no_fake_percent_for_history_or_delivery_outage(self):
        self.click(tracked=False)
        self.assertEqual(self.send().status_code, 200)
        row = self.stats()["rows"][0]
        self.assertEqual(row["tracked_clicks"], 0); self.assertIsNone(row["conversion_percent"])
        self.assertEqual(self.send(pending_events=5).status_code, 200)
        data = self.stats(); self.assertEqual(data["conversion"]["status"], "syncing")
        self.assertIsNone(data["totals"]["starts"])
        state = self.db.get(BotStartTracking, 1); state.last_heartbeat_at=self.now-timedelta(minutes=6); self.db.commit()
        self.assertEqual(self.stats()["conversion"]["status"], "stale")

    def test_legacy_start_is_retained_without_claiming_exact_conversion(self):
        self.click()
        response = self.send([self.event()]); self.assertEqual(response.status_code, 200, response.text)
        self.assertIsNone(self.db.query(BotStartEvent).one().click_id)
        data = self.stats()
        self.assertEqual(data["totals"]["converted_clicks"], 0)
        self.assertEqual(data["conversion"]["unlinked_starts_all_sources"], 1)

    def test_conflicting_or_invalid_batch_rolls_back(self):
        event = self.event(self.click())
        self.assertEqual(self.send([event]).status_code, 200)
        changed = {**event, "is_new_user": True}
        self.assertEqual(self.send([changed]).status_code, 409)
        valid = self.event(); invalid = {**self.event(), "bot_id": 456}
        self.assertEqual(self.send([valid, invalid]).status_code, 422)
        self.assertEqual(self.db.query(BotStartEvent).count(), 1)
        self.assertEqual(self.send(tracking_since=(self.since-timedelta(days=1)).isoformat()).status_code, 409)

    def test_previews_and_before_capture_clicks_excluded(self):
        self.click(preview=True); self.click(ago=31)
        self.send()
        data = self.stats(); self.assertEqual(data["total_clicks"],1)
        self.assertEqual(data["totals"]["tracked_clicks"],0)

    def test_csv_has_same_metrics_and_filters(self):
        click = self.click(); self.send([self.event(click)])
        response = self.client.get("/api/marketing/stats/export.csv?utm_source=youtube-stas")
        self.assertEqual(response.status_code, 200)
        rows = list(csv.DictReader(io.StringIO(response.text)))
        self.assertEqual(rows[0]["conversion_percent"], "100.0")
        self.assertEqual(rows[0]["returning_users"], "1")
        self.assertEqual(rows[0]["tracking_status"], "ok")

    def test_bad_date_range_is_reported(self):
        self.assertEqual(self.client.get("/api/marketing/stats?click_from=2026-12-11&click_to=2026-12-01").status_code,400)

    def test_moscow_midnight_uses_click_date_not_utc_date(self):
        click = self.click(); click.clicked_at=datetime(2026,12,10,21,30,tzinfo=timezone.utc); self.db.commit()
        self.send()
        self.assertEqual(self.stats(click_from="2026-12-11", click_to="2026-12-11")["total_clicks"],1)
        self.assertEqual(self.stats(click_from="2026-12-10", click_to="2026-12-10")["total_clicks"],0)


if __name__ == "__main__":
    unittest.main()
