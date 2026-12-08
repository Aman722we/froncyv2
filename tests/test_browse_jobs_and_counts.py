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
    role_category: str = "",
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
        "role_category": role_category,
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


class TestBrowseSoftRankingFlagAndHardVetoes(unittest.IsolatedAsyncioTestCase):
    async def test_soft_ranking_keeps_hard_vetoes_and_labels_stretch_and_different_stream(self):
        from config import settings

        # Roles: strong frontend, generic MTS with 2+ YOE gap (Stretch), neutral adjacent (Different stream),
        # plus hard vetoes (QA, Sales Engineer, Non-tech HR, Foreign US)
        strong_fe = _make_job(1, title="Frontend Engineer", company="Razorpay", skills=["react", "typescript", "css"], age_days=1)
        stretch_swe = {
            **_make_job(2, title="Product Engineer", company="Vercel", skills=["react", "typescript"], age_days=2),
            "min_yoe": 3,
        }
        adj_role = {
            **_make_job(3, title="Software Engineer", company="Cred", role_category="Software Engineering", skills=["go"], age_days=3),
            "min_yoe": 1,
        }
        qa_veto = _make_job(4, title="QA Automation Engineer (SDET)", company="Postman", skills=["react", "playwright"], age_days=1)
        sales_veto = _make_job(5, title="Sales Engineer", company="Acme", skills=["react", "typescript"], age_days=1)
        hr_veto = _make_job(6, title="HR Recruiter", company="Acme", skills=["react"], age_days=1)
        us_veto = _make_job(7, title="Frontend Engineer", company="Stripe", location="San Francisco, California", skills=["react"], age_days=1)

        # Data ML vs Data Eng conflict veto check too
        ml_user = {
            "telegram_id": 202, "bot_id": 1, "role_pref": "data",
            "skills": ["python", "pytorch", "tensorflow"], "experience_level": "1", "location_pref": "all",
        }
        de_veto = _make_job(8, title="Data Engineer", company="Databricks", skills=["spark", "dbt", "snowflake"], age_days=1)
        ml_ok = _make_job(9, title="Machine Learning Engineer", company="Sarvam", skills=["python", "pytorch"], age_days=1)

        fe_user = {
            "telegram_id": 101,
            "bot_id": 1,
            "is_onboarded": True,
            "plan": "free",
            "role_pref": "frontend",
            "skills": ["react", "typescript", "css"],
            "experience_level": "0",
            "location_pref": "all",
        }

        pool_jobs = [strong_fe, stretch_swe, adj_role, qa_veto, sales_veto, hr_veto, us_veto, de_veto, ml_ok]
        with patch.object(manual_jobs_db, "get_manual_jobs", AsyncMock(return_value=pool_jobs)):
            fe_cands = await manual_jobs_db.get_browse_candidates(fe_user, max_age_days=14, pool_limit=600)
            ml_cands = await manual_jobs_db.get_browse_candidates(ml_user, max_age_days=14, pool_limit=600)

        fe_ids = [j["id"] for j in fe_cands]
        self.assertIn(1, fe_ids)
        self.assertIn(2, fe_ids)
        self.assertIn(3, fe_ids)
        for blocked in (4, 5, 6, 7, 8):
            self.assertNotIn(blocked, fe_ids, f"Hard veto failed to block job #{blocked}")

        by_id = {j["id"]: j for j in fe_cands}
        self.assertIsNone(by_id[1]["_browse_label"])
        self.assertEqual(by_id[2]["_browse_label"], "Stretch")
        self.assertEqual(by_id[3]["_browse_label"], "Different stream")
        # Strong match ranks above Stretch / Different stream
        self.assertEqual(fe_ids[0], 1)

        # Data ML blocks Data Engineer (id=8) and keeps ML Engineer (id=9)
        ml_ids = [j["id"] for j in ml_cands]
        self.assertIn(9, ml_ids)
        self.assertNotIn(8, ml_ids)

        # Free view_jobs with BROWSE_SOFT_RANKING=True uses get_browse_candidates + shows labels & eligible count
        conn = MagicMock()
        conn.fetch = AsyncMock(return_value=[])
        cm = MagicMock()
        cm.__aenter__ = AsyncMock(return_value=conn)
        cm.__aexit__ = AsyncMock(return_value=False)
        pool = MagicMock()
        pool.acquire.return_value = cm

        update = MagicMock()
        update.effective_user.id = 101
        update.callback_query = None
        update.message.reply_text = AsyncMock()
        ctx = MagicMock()
        ctx.bot_data = {"bot_id": 1}
        ctx.user_data = {}

        with patch.object(settings, "BROWSE_SOFT_RANKING", True), \
             patch("handlers.jobs.check_and_reset_daily", AsyncMock()), \
             patch("handlers.jobs.get_user", AsyncMock(return_value=fe_user)), \
             patch("handlers.jobs.get_pool", return_value=pool), \
             patch("handlers.jobs.increment_jobs_seen", AsyncMock()), \
             patch("db.connection.get_pool", return_value=pool), \
             patch("db.manual_jobs.count_manual_jobs", AsyncMock(return_value=500)), \
             patch("db.company_prefs.get_user_company_prefs", AsyncMock(return_value=(set(), set()))), \
             patch("db.manual_jobs.get_manual_jobs", AsyncMock(return_value=pool_jobs)):
            await jobs_handler.view_jobs(update, ctx)

        rendered = update.message.reply_text.await_args.args[0]
        self.assertIn("Razorpay", rendered)
        self.assertIn("Stretch", rendered)
        self.assertIn("Different stream", rendered)
        self.assertNotIn("Postman", rendered)
        self.assertNotIn("Stripe", rendered)

    async def test_pro_interactive_filters_still_apply_under_soft_ranking(self):
        from config import settings

        high_fe = _make_job(1, title="Frontend Engineer", company="Razorpay", skills=["react", "typescript", "css"], age_days=1)
        low_stretch = {
            **_make_job(2, title="Product Engineer", company="Vercel", skills=["go"], age_days=2),
            "min_yoe": 3,
        }
        pro_user = {
            "telegram_id": 303, "bot_id": 1, "is_onboarded": True, "plan": "pro",
            "role_pref": "frontend", "skills": ["react", "typescript", "css"], "experience_level": "1", "location_pref": "all",
        }

        conn = MagicMock()
        conn.fetch = AsyncMock(return_value=[])
        cm = MagicMock()
        cm.__aenter__ = AsyncMock(return_value=conn)
        cm.__aexit__ = AsyncMock(return_value=False)
        pool = MagicMock()
        pool.acquire.return_value = cm

        update = MagicMock()
        update.effective_user.id = 303
        update.callback_query = None
        update.message.reply_text = AsyncMock()
        ctx = MagicMock()
        ctx.bot_data = {"bot_id": 1}
        ctx.user_data = {"job_filters": {"match": "high"}}

        with patch.object(settings, "BROWSE_SOFT_RANKING", True), \
             patch("handlers.jobs.check_and_reset_daily", AsyncMock()), \
             patch("handlers.jobs.get_user", AsyncMock(return_value=pro_user)), \
             patch("handlers.jobs.get_pool", return_value=pool), \
             patch("handlers.jobs.increment_jobs_seen", AsyncMock()), \
             patch("db.connection.get_pool", return_value=pool), \
             patch("db.manual_jobs.count_manual_jobs", AsyncMock(return_value=500)), \
             patch("db.company_prefs.get_user_company_prefs", AsyncMock(return_value=(set(), set()))), \
             patch("db.manual_jobs.get_manual_jobs", AsyncMock(return_value=[high_fe, low_stretch])):
            await jobs_handler.view_jobs(update, ctx)

        rendered = update.message.reply_text.await_args.args[0]
        self.assertIn("Razorpay", rendered)
        self.assertNotIn("Vercel", rendered)


if __name__ == "__main__":
    unittest.main()
