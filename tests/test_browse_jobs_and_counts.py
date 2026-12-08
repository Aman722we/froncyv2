"""
Tests for Browse Jobs (/jobs) pool expansion (>100 rows), mute & geo filtering across Free/Pro,
and retention-scoped count_manual_jobs / cleanup_old_manual_jobs queries.
"""
import os
import sys
import unittest
from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock, MagicMock, patch

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

import db.manual_jobs as manual_jobs_db
import handlers.jobs as jobs_handler


def _make_job(
    jid: int,
    title: str = "Frontend Engineer",
    company: str = "Razorpay",
    company_id: int = 200,
    location: str = "Bengaluru, India",
    workplace_type: str = "Hybrid",
    skills: list[str] | None = None,
    age_days: int = 2,
) -> dict:
    now = datetime.now(timezone.utc)
    return {
        "id": jid,
        "title": title,
        "company": company,
        "company_id": company_id,
        "location": location,
        "workplace_type": workplace_type,
        "skills": skills if skills is not None else ["react", "typescript", "javascript"],
        "min_yoe": 1,
        "salary": "20 LPA",
        "url": f"https://example.com/jobs/{jid}",
        "posted_at": now - timedelta(days=age_days),
        "first_seen_at": now - timedelta(days=age_days),
        "posted_at_precision": "datetime",
        "source_provider": "GREENHOUSE",
        "is_active": True,
        "is_manual": True,
        "is_aggregator": False,
    }


class TestBrowsePoolAndCounts(unittest.IsolatedAsyncioTestCase):
    async def test_personalized_manual_jobs_scans_more_than_100_rows(self):
        captured_limits = []

        async def _fake_get_manual_jobs(skills=None, location="both", limit=20, offset=0):
            captured_limits.append(limit)
            # First 120 are backend/non-frontend, followed by valid frontend roles
            pool = [
                _make_job(1000 + i, title="Data Warehouse Architect", skills=["snowflake", "dbt"])
                for i in range(120)
            ]
            pool.append(_make_job(2001, title="Frontend Engineer", skills=["react", "typescript"]))
            return pool[:limit]

        user = {
            "telegram_id": 101,
            "bot_id": 1,
            "role_pref": "frontend",
            "skills": ["react", "typescript"],
            "experience_level": "1",
            "location_pref": "all",
        }
        with patch.object(manual_jobs_db, "get_manual_jobs", side_effect=_fake_get_manual_jobs):
            jobs = await manual_jobs_db.get_personalized_manual_jobs(user, limit=200, max_age_days=14, bot_id=1)

        self.assertGreaterEqual(captured_limits[0], 600)
        self.assertIn(2001, [j["id"] for j in jobs])

    async def test_pro_browse_blocks_muted_companies_and_foreign_us_jobs(self):
        india_fe = _make_job(1, title="Frontend Engineer", company="Razorpay", company_id=10, location="Bengaluru, India")
        muted_fe = _make_job(2, title="TypeScript Engineer", company="Jobgether", company_id=54, location="India")
        us_fe = _make_job(
            3,
            title="Senior Forward Deployed Engineer",
            company="Databricks",
            company_id=60,
            location="Atlanta, Georgia; Indiana; Chicago, Illinois; United States",
        )

        pro_user = {
            "telegram_id": 8619554269,
            "bot_id": 1,
            "is_onboarded": True,
            "plan": "pro",
            "role_pref": "frontend",
            "skills": ["react", "typescript"],
            "experience_level": "5_plus",
            "location_pref": "all",
        }

        conn = MagicMock()
        conn.fetch = AsyncMock(return_value=[])
        cm = MagicMock()
        cm.__aenter__ = AsyncMock(return_value=conn)
        cm.__aexit__ = AsyncMock(return_value=False)
        pool = MagicMock()
        pool.acquire.return_value = cm

        update = MagicMock()
        update.effective_user.id = 8619554269
        update.callback_query = None
        update.message.reply_text = AsyncMock()
        ctx = MagicMock()
        ctx.bot_data = {"bot_id": 1}
        ctx.user_data = {}

        with patch("handlers.jobs.check_and_reset_daily", AsyncMock()), \
             patch("handlers.jobs.get_user", AsyncMock(return_value=pro_user)), \
             patch("handlers.jobs.get_pool", return_value=pool), \
             patch("handlers.jobs.increment_jobs_seen", AsyncMock()), \
             patch("db.connection.get_pool", return_value=pool), \
             patch("db.manual_jobs.count_manual_jobs", AsyncMock(return_value=500)), \
             patch("db.company_prefs.get_user_company_prefs", AsyncMock(return_value=({54}, set()))), \
             patch("db.manual_jobs.get_personalized_manual_jobs", AsyncMock(return_value=[india_fe, muted_fe, us_fe])):
            await jobs_handler.view_jobs(update, ctx)

        rendered_msg = update.message.reply_text.await_args.args[0]
        self.assertIn("Razorpay", rendered_msg)
        self.assertNotIn("Jobgether", rendered_msg)
        self.assertNotIn("Databricks", rendered_msg)

    async def test_count_manual_jobs_uses_retention_window_and_cleanup_make_interval(self):
        manual_jobs_db._active_count_cache = None
        conn = MagicMock()
        conn.fetchrow = AsyncMock(return_value={"cnt": 656})
        conn.execute = AsyncMock(return_value="UPDATE 2553")
        cm = MagicMock()
        cm.__aenter__ = AsyncMock(return_value=conn)
        cm.__aexit__ = AsyncMock(return_value=False)
        pool = MagicMock()
        pool.acquire.return_value = cm

        with patch.object(manual_jobs_db, "get_pool", return_value=pool):
            cnt = await manual_jobs_db.count_manual_jobs(max_age_days=14)
            deleted = await manual_jobs_db.cleanup_old_manual_jobs(days=14)

        self.assertEqual(cnt, 656)
        self.assertIn("make_interval", conn.fetchrow.await_args.args[0])
        self.assertEqual(deleted, 2553)
        self.assertIn("make_interval", conn.execute.await_args.args[0])


if __name__ == "__main__":
    unittest.main()
