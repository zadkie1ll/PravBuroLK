import importlib.util
import unittest
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from app.auth import require_staff
from app.db import Base, get_db
from app.main import app
from app.models import BotBlock, MarketingClick, MarketingLink, UtmMedium, UtmSource
from app.routers.marketing import BOT_BASE_URL


class BotStartLinksTests(unittest.TestCase):
    def setUp(self):
        self.engine = create_engine(
            "sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool,
        )
        Base.metadata.create_all(self.engine)
        self.db = Session(self.engine)
        self.source = UtmSource(code="vk")
        self.medium = UtmMedium(code="social")
        self.block = BotBlock(key="banki", title="Банки", is_active=False)
        self.db.add_all([self.source, self.medium, self.block])
        self.db.commit()
        self.payload = {
            "link_type": "bot",
            "utm_source_id": self.source.id,
            "utm_medium_id": self.medium.id,
            "utm_campaign": "campaign",
        }
        app.dependency_overrides[get_db] = lambda: self.db
        app.dependency_overrides[require_staff] = lambda: {"is_staff": True}
        self.client = TestClient(app)

    def tearDown(self):
        self.client.close()
        app.dependency_overrides.clear()
        self.db.close()
        self.engine.dispose()

    def legacy_link(self, source, block_id):
        link = MarketingLink(
            source=source, link_type="bot", destination=BOT_BASE_URL,
            utm_source_id=self.source.id, utm_medium_id=self.medium.id,
            utm_campaign="legacy", bot_block_id=block_id,
        )
        self.db.add(link)
        self.db.commit()
        return link

    def test_create_bot_link_without_block_and_reuse_it(self):
        response = self.client.post("/api/marketing/links", json=self.payload)
        self.assertEqual(response.status_code, 200, response.text)
        self.assertIsNone(response.json()["link"]["bot_block"])
        self.assertFalse(response.json()["is_existing"])
        repeat = self.client.post("/api/marketing/links", json=self.payload)
        self.assertTrue(repeat.json()["is_existing"])
        self.assertEqual(repeat.json()["link"]["id"], response.json()["link"]["id"])
        self.assertIsNone(self.db.query(MarketingLink).one().bot_block_id)

    def test_block_selection_is_rejected_by_api(self):
        for key in ("bot_block_id", "bot_block"):
            with self.subTest(key=key):
                response = self.client.post(
                    "/api/marketing/links", json={**self.payload, key: self.block.id},
                )
                self.assertEqual(response.status_code, 400 if key == "bot_block_id" else 422, response.text)
        self.assertEqual(self.db.query(MarketingLink).count(), 0)

    def test_block_management_endpoints_are_removed(self):
        self.assertEqual(
            self.client.post("/api/marketing/dictionaries/bot-blocks", json={"key": "new", "title": "New"}).status_code,
            404,
        )
        self.assertEqual(
            self.client.patch(f"/api/marketing/dictionaries/bot-blocks/{self.block.id}/toggle").status_code,
            404,
        )
        self.assertEqual(self.client.get("/api/marketing/dictionaries").json()["bot_blocks"], [])


    def test_dictionary_migration_restores_six_entries_and_preserves_existing_ids(self):
        existing = BotBlock(key="consultation", title="Old consultation", is_active=False)
        self.db.add(existing)
        self.db.commit()
        existing_id = existing.id
        migration_path = Path(__file__).parents[1] / "alembic/versions/0005_new_bot_entry_blocks.py"
        spec = importlib.util.spec_from_file_location("bot_entries_migration", migration_path)
        migration = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(migration)
        with patch("alembic.op.get_bind", return_value=self.db.connection()):
            migration.upgrade()
        self.db.commit()
        self.db.expire_all()
        response = self.client.get("/api/marketing/dictionaries")
        self.assertEqual(len(response.json()["bot_blocks"]), 6)
        self.assertEqual(self.db.get(BotBlock, existing_id).key, "consultation")
        self.assertTrue(self.db.get(BotBlock, existing_id).is_active)

    def test_microloans_migration_adds_one_active_destination_idempotently(self):
        migration_path = Path(__file__).parents[1] / "alembic/versions/0006_microloans_bot_entry.py"
        spec = importlib.util.spec_from_file_location("microloans_migration", migration_path)
        migration = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(migration)
        with patch("alembic.op.get_bind", return_value=self.db.connection()):
            migration.upgrade()
            migration.upgrade()
        self.db.commit()
        dictionary = self.client.get("/api/marketing/dictionaries").json()["bot_blocks"]
        self.assertEqual(len(dictionary), 1)
        self.assertEqual(dictionary[0]["key"], "microloans")
        self.assertEqual(dictionary[0]["title"], "Защита от микрозаймов")

    def test_select_each_new_bot_destination_and_keep_utm(self):
        for key in ("consultation", "referral", "bailiffspack", "collectorspack", "mfcpack", "lawyerchecklist", "microloans"):
            with self.subTest(key=key):
                block = BotBlock(key=key, title=key, is_active=True)
                self.db.add(block)
                self.db.commit()
                payload = {
                    **self.payload, "bot_block_id": block.id,
                    "utm_content": "creative", "utm_term": "keyword",
                }
                response = self.client.post("/api/marketing/links", json=payload)
                self.assertEqual(response.status_code, 200, response.text)
                link = response.json()["link"]
                self.assertEqual(link["bot_block"], key)
                redirect = self.client.get(f"/go?source={link['source']}", follow_redirects=False)
                self.assertEqual(redirect.headers["location"], f"{BOT_BASE_URL}?start={key}_vk_social_campaign_creative_keyword")
                self.assertEqual(link["redirect_url"], redirect.headers["location"])
                metadata = self.client.get(f"/go/bot-metadata/{link['id']}").json()
                self.assertEqual(metadata["bot_block"], key)
                self.assertEqual(metadata["utm_source"], "vk")
                self.assertEqual(metadata["utm_medium"], "social")
                self.assertEqual(metadata["utm_campaign"], "campaign")
                self.assertEqual(metadata["utm_content"], "creative")
                self.assertEqual(metadata["utm_term"], "keyword")
                repeated = self.client.post("/api/marketing/links", json=payload)
                self.assertTrue(repeated.json()["is_existing"])
                self.assertEqual(repeated.json()["link"]["id"], link["id"])
        dictionary = self.client.get("/api/marketing/dictionaries").json()["bot_blocks"]
        self.assertEqual(len(dictionary), 7)

    def test_selected_destination_rejects_tags_exceeding_telegram_limit(self):
        block = BotBlock(key="collectorspack", title="Коллекторы", is_active=True)
        self.db.add(block)
        self.db.commit()
        payload = {**self.payload, "bot_block_id": block.id, "utm_campaign": "c" * 50}
        response = self.client.post("/api/marketing/links", json=payload)
        self.assertEqual(response.status_code, 400)
        self.assertIn("64", response.json()["detail"])
        self.assertEqual(self.db.query(MarketingLink).count(), 0)

    def test_selected_destination_accepts_exactly_64_characters(self):
        block = BotBlock(key="collectorspack", title="Коллекторы", is_active=True)
        self.db.add(block)
        self.db.commit()
        prefix = "collectorspack_vk_social_"
        campaign = "c" * (64 - len(prefix))
        payload = {**self.payload, "bot_block_id": block.id, "utm_campaign": campaign}
        response = self.client.post("/api/marketing/links", json=payload)
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json()["link"]["redirect_url"], f"{BOT_BASE_URL}?start={prefix}{campaign}")
        response = self.client.post("/api/marketing/links", json={**payload, "utm_campaign": campaign + "c"})
        self.assertEqual(response.status_code, 400)

    def test_existing_selected_destination_gets_readable_tags_without_database_changes(self):
        block = BotBlock(key="collectorspack", title="Коллекторы", is_active=True)
        self.db.add(block)
        self.db.commit()
        link = self.legacy_link("gl5rcbw", block.id)
        link.destination = f"{BOT_BASE_URL}?start=collectorspack"
        link.utm_campaign = "anticollektor"
        self.db.commit()
        redirect = self.client.get("/go?source=gl5rcbw", follow_redirects=False)
        self.assertEqual(redirect.headers["location"], f"{BOT_BASE_URL}?start=collectorspack_vk_social_anticollektor")
        link.utm_campaign = "c" * 50
        self.db.commit()
        redirect = self.client.get("/go?source=gl5rcbw", follow_redirects=False)
        self.assertEqual(redirect.headers["location"], f"{BOT_BASE_URL}?start=blockref_{link.id}")

    def test_site_link_rejects_bot_destination(self):
        response = self.client.post("/api/marketing/links", json={
            **self.payload, "link_type": "site", "destination": "https://example.com",
            "bot_block_id": self.block.id,
        })
        self.assertEqual(response.status_code, 400, response.text)

    def test_old_disabled_block_and_blockless_links_start_normally(self):
        for source, block_id in (("legacy", self.block.id), ("blockless", None)):
            with self.subTest(source=source):
                link = self.legacy_link(source, block_id)
                for _ in range(2):
                    response = self.client.get(f"/go?source={source}", follow_redirects=False)
                    self.assertEqual(response.status_code, 302)
                    self.assertEqual(response.headers["location"], f"{BOT_BASE_URL}?start=start_vk_social_legacy")
                self.assertEqual(
                    self.db.query(MarketingClick).filter_by(link_id=link.id).count(), 1,
                )
        self.assertEqual(self.db.query(BotBlock).one().key, "banki")

    def test_new_bot_link_redirect_and_stats_use_start(self):
        response = self.client.post("/api/marketing/links", json=self.payload)
        source = response.json()["link"]["source"]
        redirect = self.client.get(f"/go?source={source}", follow_redirects=False)
        self.assertEqual(redirect.headers["location"], f"{BOT_BASE_URL}?start=start_vk_social_campaign")
        stats = self.client.get("/api/marketing/stats")
        self.assertEqual(stats.status_code, 200, stats.text)
        self.assertEqual([(r["group_value"], r["clicks"]) for r in stats.json()["rows"]], [(f"{BOT_BASE_URL}?start=start_vk_social_campaign", 1)])

    def test_source_medium_campaign_and_optional_tags_are_forwarded(self):
        self.source.code = "tiktok-old"
        self.medium.code = "organic"
        self.db.commit()
        for content, term, suffix in (("", "", ""), ("", "keyword", "__keyword"), ("clip", "keyword", "_clip_keyword")):
            with self.subTest(content=content, term=term):
                response = self.client.post("/api/marketing/links", json={
                    **self.payload, "utm_campaign": "moderation", "utm_content": content, "utm_term": term,
                })
                source = response.json()["link"]["source"]
                redirect = self.client.get(f"/go?source={source}", follow_redirects=False)
                self.assertEqual(
                    redirect.headers["location"],
                    f"{BOT_BASE_URL}?start=start_tiktok-old_organic_moderation{suffix}",
                )

    def test_long_tags_use_resolvable_reference_without_recording_extra_click(self):
        self.source.code = "a" * 100
        self.db.commit()
        response = self.client.post("/api/marketing/links", json={
            **self.payload, "utm_campaign": "b" * 100, "utm_content": "clip", "utm_term": "keyword",
        })
        link = response.json()["link"]
        redirect = self.client.get(f"/go?source={link['source']}", follow_redirects=False)
        self.assertEqual(redirect.headers["location"], f"{BOT_BASE_URL}?start=startref_{link['id']}")
        metadata = self.client.get(f"/go/bot-metadata/{link['id']}")
        self.assertEqual(metadata.status_code, 200, metadata.text)
        self.assertEqual(metadata.json(), {
            "utm_source": "a" * 100, "utm_medium": "social", "utm_campaign": "b" * 100,
            "utm_content": "clip", "utm_term": "keyword",
        })
        self.assertEqual(self.db.query(MarketingClick).count(), 1)
        self.assertEqual(self.client.get("/go/bot-metadata/99999").status_code, 404)

    def test_payload_boundary_and_imported_underscore_values(self):
        prefix = "start_vk_social_"
        for campaign_length in (64 - len(prefix), 65 - len(prefix)):
            response = self.client.post("/api/marketing/links", json={
                **self.payload, "utm_campaign": "a" * campaign_length,
            })
            link = response.json()["link"]
            redirect = self.client.get(f"/go?source={link['source']}", follow_redirects=False)
            payload = redirect.headers["location"].split("?start=")[1]
            self.assertLessEqual(len(payload), 64)
            self.assertEqual(payload.startswith("startref_"), campaign_length == 65 - len(prefix))
        self.source.code = "legacy_source"
        self.db.commit()
        link = self.legacy_link("imported", self.block.id)
        redirect = self.client.get("/go?source=imported", follow_redirects=False)
        self.assertEqual(redirect.headers["location"], f"{BOT_BASE_URL}?start=startref_{link.id}")
        self.assertEqual(self.client.get(f"/go/bot-metadata/{link.id}").json()["utm_source"], "legacy_source")

    def test_site_and_other_links_keep_their_utm_parameters(self):
        for kind in ("site", "other"):
            with self.subTest(kind=kind):
                response = self.client.post("/api/marketing/links", json={
                    **self.payload, "link_type": kind, "destination": "https://example.com/?existing=1",
                    "utm_content": "video", "utm_term": "term",
                })
                self.assertEqual(response.status_code, 200, response.text)
                source = response.json()["link"]["source"]
                redirect = self.client.get(f"/go?source={source}", follow_redirects=False)
                destination = redirect.headers["location"]
                self.assertIn("existing=1&utm_", destination)
                self.assertIn("utm_campaign=campaign", destination)
                self.assertIn("utm_content=video", destination)
                self.assertIn("utm_term=term", destination)
                self.assertEqual("utm_source=vk" in destination, kind == "site")


if __name__ == "__main__":
    unittest.main()
