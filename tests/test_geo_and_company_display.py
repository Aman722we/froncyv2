"""
Tests for word-boundary Indiana/US geo rejection (ingestion + instant alerts)
and consistent '500+' tracked companies display across bots.
"""
import os
import sys
import unittest
from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock, MagicMock, patch

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

import services.career_sync as career_sync_mod
from utils.geo_classifier import classify_job, is_location_foreign, is_location_india, matches_user_location_pref
from utils.helpers import format_tracked_companies_count
from utils.keyboards import onboarding_complete_keyboard, onboarding_plan_actions_keyboard
from utils.messages import onboarding_plan_status_message, onboarding_preview_message


SALESFORCE_LOC = "Indiana - Indianapolis, Illinois - Chicago, Georgia - Atlanta, Washington - Seattle"
DATABRICKS_LOC = (
    "Atlanta, Georgia; Austin, Texas; Boston, Massachusetts; Chicago, Illinois; Connecticut; "
    "Dallas, Texas; Denver, Colorado; Detroit, Michigan; Florida, United States; Indiana; "
    "Kansas City, Missouri; Los Angeles, California; Minnesota; Nevada; New Jersey; New Mexico; "
    "New York City, New York; Ohio; Phoenix, Arizona; San Francisco, California; Wisconsin"
)


class TestGeoIndianaAndInstantAlertGate(unittest.IsolatedAsyncioTestCase):
    def test_indiana_and_indianapolis_never_match_india(self):
        self.assertFalse(is_location_india(SALESFORCE_LOC))
        self.assertFalse(is_location_india(DATABRICKS_LOC))
        self.assertFalse(is_location_india("Indianapolis, IN"))
        self.assertFalse(is_location_india("Indiana"))
        self.assertTrue(is_location_foreign("Indianapolis, IN"))
        self.assertTrue(is_location_foreign("Indiana"))

        # Real India locations still match cleanly
        self.assertTrue(is_location_india("Hyderabad, India"))
        self.assertTrue(is_location_india("Bengaluru, IN"))
        self.assertTrue(is_location_india("Remote - India"))

        self.assertEqual(classify_job("Success Architect", SALESFORCE_LOC), "foreign")
        self.assertEqual(classify_job("Senior Forward Deployed Engineer", DATABRICKS_LOC), "foreign")
        self.assertEqual(classify_job("Backend Engineer", "Indianapolis, IN"), "foreign")

        for pref in ("all", "both", "india", "remote", "hybrid", "onsite"):
            self.assertFalse(matches_user_location_pref(pref, {"title": "Success Architect", "location": SALESFORCE_LOC, "workplace_type": "On-site"}))
            self.assertFalse(matches_user_location_pref(pref, {"title": "Senior Forward Deployed Engineer", "location": DATABRICKS_LOC, "workplace_type": "Hybrid"}))

    def test_career_sync_ingestion_blocks_indiana_us_jobs(self):
        self.assertFalse(career_sync_mod.is_relevant_tech_job("Success Architect", "Engineering", SALESFORCE_LOC))
        self.assertFalse(career_sync_mod.is_relevant_tech_job("Senior Forward Deployed Engineer (Retail)", "Data", DATABRICKS_LOC))
        self.assertFalse(career_sync_mod.is_relevant_tech_job("Backend Engineer", "Engineering", "Remote, Indiana"))
        self.assertTrue(career_sync_mod.is_relevant_tech_job("Backend Engineer", "Engineering", "Hyderabad, India"))
        self.assertTrue(career_sync_mod.is_relevant_tech_job("Frontend Engineer", "Engineering", "Remote"))

    async def test_instant_alert_pipeline_skips_us_jobs_even_if_in_db(self):
        now = datetime.now(timezone.utc)
        us_job = {
            "id": 9901,
            "title": "Success Architect",
            "company": "Salesforce",
            "company_id": 50,
            "location": SALESFORCE_LOC,
            "workplace_type": "On-site",
            "skills": ["javascript", "react", "node.js", "python", "rest apis"],
            "min_yoe": 3,
            "max_yoe": None,
            "posted_at": now - timedelta(minutes=10),
            "first_seen_at": now - timedelta(minutes=10),
            "posted_at_precision": "datetime",
            "source_provider": "WORKDAY",
            "has_verified_pub_date": True,
            "is_aggregator": False,
        }
        pro_user = {
            "telegram_id": 8619554269,
            "bot_id": 1,
            "skills": ["javascript", "react", "node.js", "python", "rest apis"],
            "location_pref": "all",
            "plan": "pro",
            "experience_level": "2",
            "batch_year": None,
            "role_pref": "fullstack",
            "is_trial": False,
            "trial_expires_at": None,
            "notify_instant_alerts": True,
            "silent_night_mode": False,
            "alerts_paused_until": None,
            "is_blocked": False,
            "company_filter_mode": "all",
        }

        conn = MagicMock()
        # First fetch = job_rows, second = pro/trial user_rows, third = free_user_rows
        conn.fetch = AsyncMock(side_effect=[[us_job], [pro_user], []])
        cm = MagicMock()
        cm.__aenter__ = AsyncMock(return_value=conn)
        cm.__aexit__ = AsyncMock(return_value=False)
        pool = MagicMock()
        pool.acquire.return_value = cm

        safe_send_mock = AsyncMock(return_value=True)
        fake_app = MagicMock(bot=MagicMock())

        with patch("services.career_sync.get_pool", return_value=pool), \
             patch("services.scheduler._bot_app", fake_app), \
             patch("bot_registry.get_app_for_bot_id", return_value=fake_app), \
             patch("db.company_prefs.load_all_active_company_prefs", AsyncMock(return_value=({}, {}))), \
             patch("utils.safe_send.safe_send_message", safe_send_mock), \
             patch("db.tracker.log_instant_alert_sent", AsyncMock()), \
             patch("db.manual_jobs.log_jobs_sent", AsyncMock()):
            await career_sync_mod._notify_users_for_new_jobs([9901])

        safe_send_mock.assert_not_awaited()


class TestTrackedCompaniesAccurateDisplay(unittest.TestCase):
    def test_exact_count_below_500_and_curated_fallback(self):
        self.assertEqual(format_tracked_companies_count(381), "381")
        self.assertEqual(format_tracked_companies_count(0), "curated")
        self.assertEqual(format_tracked_companies_count(None), "curated")
        self.assertEqual(format_tracked_companies_count(520), "520")
        self.assertEqual(format_tracked_companies_count(534), "534")

        kb1 = onboarding_complete_keyboard(tracked_url="https://example.com/sheet", tracked_count=381, bot_name="Froncy")
        kb2 = onboarding_plan_actions_keyboard(tracked_url="https://example.com/sheet", tracked_count=381, bot_name="Froncy Frontend")
        kb_none = onboarding_complete_keyboard(tracked_url="https://example.com/sheet", tracked_count=None, bot_name="Froncy")
        self.assertEqual(kb1.inline_keyboard[-1][0].text, "📋 Tracked Companies by Froncy (381)")
        self.assertEqual(kb2.inline_keyboard[-1][0].text, "📋 Tracked Companies by Froncy Frontend (381)")
        self.assertEqual(kb_none.inline_keyboard[-1][0].text, "📋 Tracked Companies by Froncy")

        msg1 = onboarding_preview_message([], header_mode="empty", tracked_count=381)
        msg2 = onboarding_plan_status_message(plan="free", pricing={"current_price": 99}, tracked_count=381)
        self.assertIn("381", msg1)
        self.assertNotIn("500", msg1)
        self.assertIn("381", msg2)
        self.assertNotIn("500", msg2)


if __name__ == "__main__":
    unittest.main()
