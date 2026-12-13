"""
QA Tests for RFC-013: Post-Onboarding Compact 3-Job Live Preview
- Fresh-first bucketing (<=1d -> <=3d -> <=7d), 50% score floor, max 3 cap
- Strict source_type == 'CAREER_PAGE' filtering (no silent fallback)
- Non-mutating scoring & concurrent multi-profile cache isolation
- Exact numeric header rules ('live' vs 'recent' vs 'empty')
- Plan-aware copy (free + dynamic pricing, trial alerts ON/OFF, paid)
- jobs_sent_log source='onb_preview' isolation (excluded from default cooldown, included when requested)
- manual_view_<id>_onb callback parsing, inactive job graceful handling, src=onb_preview click tracking
- _complete_onboarding integration with ENABLE_FREE_TRIAL=False and disable_notification=True
"""
import os
import re
import sys
import unittest
from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock, MagicMock, patch

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

import db.manual_jobs as manual_jobs_db
from handlers.jobs import view_job_detail
from handlers.start import _complete_onboarding
from utils.helpers import is_paid_plan
from utils.keyboards import (
    job_detail_keyboard,
    onboarding_plan_actions_keyboard,
    onboarding_preview_keyboard,
)
from utils.messages import onboarding_plan_status_message, onboarding_preview_message


def _make_job(
    jid: int,
    title: str = "Software Engineer",
    company: str = "Acme",
    skills: list[str] | None = None,
    age_hours: float = 2.0,
    source_type: str | None = "CAREER_PAGE",
    is_active: bool = True,
    company_id: int | None = 100,
    salary: str = "20 LPA",
    now_utc: datetime | None = None,
) -> dict:
    now_utc = now_utc or datetime(2026, 12, 1, 12, 0, tzinfo=timezone.utc)
    posted_at = now_utc - timedelta(hours=age_hours)
    return {
        "id": jid,
        "title": title,
        "company": company,
        "url": f"https://example.com/jobs/{jid}",
        "location": "Bengaluru",
        "workplace_type": "Hybrid",
        "salary": salary,
        "skills": skills if skills is not None else ["python", "react", "sql"],
        "min_yoe": 0,
        "posted_at": posted_at,
        "first_seen_at": posted_at,
        "posted_at_precision": "datetime",
        "source_provider": "GREENHOUSE",
        "source_type": source_type,
        "is_active": is_active,
        "company_id": company_id,
    }


def _make_user(
    uid: int = 101,
    skills: list[str] | None = None,
    role_pref: str = "fullstack",
    plan: str = "free",
    exp: str = "1",
) -> dict:
    return {
        "telegram_id": uid,
        "bot_id": 1,
        "skills": skills if skills is not None else ["python", "react", "sql"],
        "role_pref": role_pref,
        "experience_level": exp,
        "location_pref": "both",
        "plan": plan,
        "notify_instant_alerts": True,
        "is_onboarded": True,
    }


class TestRFC013ScorerAndRules(unittest.TestCase):
    def setUp(self):
        self.now = datetime(2026, 12, 1, 12, 0, tzinfo=timezone.utc)

    def test_fresh_first_bucketing_and_score_floor(self):
        user = _make_user()
        pool = [
            _make_job(1, title="Fullstack Developer", age_hours=80.0, now_utc=self.now),          # >3d (bucket 2)
            _make_job(2, title="Fullstack Engineer", age_hours=4.0, now_utc=self.now),           # <=1d (bucket 0)
            _make_job(3, title="Software Engineer", age_hours=36.0, now_utc=self.now),           # <=3d (bucket 1)
            _make_job(4, title="Old Role", age_hours=200.0, now_utc=self.now),                  # >7d excluded
            _make_job(5, title="Accountant", skills=["tally", "gst"], salary="", age_hours=2.0, now_utc=self.now),  # low score <50
        ]
        res = manual_jobs_db._score_onboarding_preview_candidates(user, pool, set(), set(), now_utc=self.now)
        ids = [j["id"] for j in res["jobs"]]
        self.assertEqual(ids, [2, 3, 1])
        self.assertEqual(res["buckets"], (1, 1, 1))
        self.assertEqual(res["header_mode"], "live")  # only 1 job >3d (<2)

    def test_strict_source_type_career_page_no_fallback(self):
        user = _make_user()
        pool = [
            _make_job(10, source_type=None, age_hours=1.0, now_utc=self.now),
            _make_job(11, source_type="manual", age_hours=1.0, now_utc=self.now),
            _make_job(12, source_type="CAREER_PAGE", age_hours=2.0, now_utc=self.now),
        ]
        res = manual_jobs_db._score_onboarding_preview_candidates(user, pool, set(), set(), now_utc=self.now)
        self.assertEqual([j["id"] for j in res["jobs"]], [12])

    def test_cache_non_mutation_for_concurrent_users(self):
        u_py = _make_user(uid=1, skills=["python", "django", "postgresql"], role_pref="backend")
        u_fe = _make_user(uid=2, skills=["react", "typescript", "css"], role_pref="frontend")
        cached_pool = [
            _make_job(20, title="Python Backend Engineer", skills=["python", "django", "postgresql"], now_utc=self.now),
            _make_job(21, title="Frontend React Engineer", skills=["react", "typescript", "css"], now_utc=self.now),
        ]
        snapshot_before = [dict(j) for j in cached_pool]

        res_py = manual_jobs_db._score_onboarding_preview_candidates(u_py, cached_pool, set(), set(), now_utc=self.now)
        res_fe = manual_jobs_db._score_onboarding_preview_candidates(u_fe, cached_pool, set(), set(), now_utc=self.now)

        self.assertEqual(res_py["jobs"][0]["id"], 20)
        self.assertEqual(res_fe["jobs"][0]["id"], 21)
        # Cached dicts must stay untouched
        for orig, after in zip(snapshot_before, cached_pool):
            self.assertNotIn("_preview_score", after)
            self.assertEqual(orig, after)

    def test_header_mode_threshold_variants(self):
        user = _make_user()
        # Variant 1: 2 of 3 older than 3d -> 'recent'
        pool_recent = [
            _make_job(1, age_hours=5.0, now_utc=self.now),
            _make_job(2, age_hours=90.0, now_utc=self.now),
            _make_job(3, age_hours=100.0, now_utc=self.now),
        ]
        res1 = manual_jobs_db._score_onboarding_preview_candidates(user, pool_recent, set(), set(), now_utc=self.now)
        self.assertEqual(res1["header_mode"], "recent")

        # Variant 2: single job >3d -> 'recent'
        pool_single_old = [_make_job(4, age_hours=90.0, now_utc=self.now)]
        res2 = manual_jobs_db._score_onboarding_preview_candidates(user, pool_single_old, set(), set(), now_utc=self.now)
        self.assertEqual(res2["header_mode"], "recent")

        # Variant 3: 0 eligible matches -> 'empty'
        res3 = manual_jobs_db._score_onboarding_preview_candidates(user, [], set(), set(), now_utc=self.now)
        self.assertEqual(res3["header_mode"], "empty")
        self.assertEqual(res3["jobs"], [])

    def test_plan_aware_copy_and_dynamic_pricing(self):
        job1 = {**_make_job(31, now_utc=self.now), "_preview_score": 88}
        job2 = {**_make_job(32, title=" C++ / Backend (SDE-1) ", company=" Acme.ai! ", now_utc=self.now), "_preview_score": 82}

        # Message 1: Preview + spacing + trimmed titles, NO plan clutter
        preview_msg = onboarding_preview_message(
            [job1, job2], header_mode="live", tracked_count=534, now_utc=self.now
        )
        self.assertIn("Profile setup complete\\!*\n\n⚡ *Live Openings Matching Your Profile*\n\n1\\.", preview_msg)
        self.assertIn("*C\\+\\+ / Backend \\(SDE\\-1\\)*", preview_msg)
        self.assertIn("*Acme\\.ai\\!*", preview_msg)
        self.assertIn("\n\n2\\.", preview_msg)
        self.assertIn("Tap a job below for details \\& apply link", preview_msg)
        self.assertNotIn("Free Plan Active", preview_msg)

        empty_msg = onboarding_preview_message([], header_mode="empty", tracked_count=534)
        self.assertIn("No recent high\\-fit matches", empty_msg)
        self.assertIsNone(onboarding_preview_keyboard([]))

        preview_kb = onboarding_preview_keyboard([job1, job2])
        preview_cbs = [btn.callback_data for row in preview_kb.inline_keyboard for btn in row]
        preview_texts = [btn.text for row in preview_kb.inline_keyboard for btn in row]
        self.assertEqual(preview_cbs, ["manual_view_31_onb", "manual_view_32_onb"])
        self.assertEqual(preview_texts, ["View #1", "View #2"])

        # Message 2: Free plan uses dynamic pricing (199, NOT hardcoded 99)
        free_plan_msg = onboarding_plan_status_message(
            plan="free", pricing={"current_price": 199}, tracked_count=534
        )
        self.assertIn("Free Plan Active", free_plan_msg)
        self.assertIn("\n\n⚡ *Pro", free_plan_msg)
        self.assertIn("₹199/mo", free_plan_msg)
        self.assertNotIn("₹99/mo", free_plan_msg)
        self.assertIn("500\\+", free_plan_msg)

        free_kb = onboarding_plan_actions_keyboard(plan="free", upgrade_price=199, tracked_url="https://sheet", tracked_count=534)
        flat_cbs = [btn.callback_data for row in free_kb.inline_keyboard for btn in row if btn.callback_data]
        flat_texts = [btn.text for row in free_kb.inline_keyboard for btn in row]
        self.assertIn("upgrade_pro", flat_cbs)
        self.assertIn("menu_daily", flat_cbs)
        self.assertTrue(any("199/mo" in t for t in flat_texts))

        # Trial plan (alerts ON vs OFF) has no upgrade CTA
        trial_on = onboarding_plan_status_message(
            plan="trial", notify_instant_alerts=True, trial_expires_at=self.now + timedelta(days=7)
        )
        trial_off = onboarding_plan_status_message(
            plan="trial", notify_instant_alerts=False, trial_expires_at=self.now + timedelta(days=7)
        )
        self.assertIn("Automated alerts are enabled", trial_on)
        self.assertIn("paused in Notification Settings", trial_off)
        trial_kb = onboarding_plan_actions_keyboard(plan="trial", upgrade_price=199)
        self.assertNotIn("upgrade_pro", [b.callback_data for r in trial_kb.inline_keyboard for b in r if b.callback_data])

        # Paid plan has Pro active message and no upgrade CTA
        self.assertTrue(is_paid_plan("pro"))
        self.assertFalse(is_paid_plan("trial"))
        paid_msg = onboarding_plan_status_message(plan="pro")
        self.assertIn("Pro Plan Active", paid_msg)
        paid_kb = onboarding_plan_actions_keyboard(plan="pro", upgrade_price=199)
        self.assertNotIn("upgrade_pro", [b.callback_data for r in paid_kb.inline_keyboard for b in r if b.callback_data])

    def test_callback_pattern_and_detail_keyboard_onb_src(self):
        cb = "manual_view_9999999_onb"
        self.assertLessEqual(len(cb.encode("utf-8")), 64)
        self.assertIsNotNone(re.match(r"^(job_view_|manual_view_|revisit_manual_)", cb))

        job = _make_job(99, now_utc=self.now)
        job["is_manual"] = True
        with patch("utils.helpers.get_base_url", return_value="https://froncy.test"):
            kb = job_detail_keyboard(job, plan="free", from_onb=True, user_id=101)
        urls = [b.url for r in kb.inline_keyboard for b in r if b.url]
        cbs = [b.callback_data for r in kb.inline_keyboard for b in r if b.callback_data]
        self.assertTrue(any("src=onb_preview" in u for u in urls))
        self.assertIn("menu_daily", cbs)


class TestRFC013AsyncAndIntegration(unittest.IsolatedAsyncioTestCase):
    async def test_jobs_sent_log_source_isolation_queries(self):
        conn = MagicMock()
        conn.fetch = AsyncMock(return_value=[{"job_id": 55}])
        conn.executemany = AsyncMock()
        cm = MagicMock()
        cm.__aenter__ = AsyncMock(return_value=conn)
        cm.__aexit__ = AsyncMock(return_value=False)
        pool = MagicMock()
        pool.acquire.return_value = cm

        with patch.object(manual_jobs_db, "get_pool", return_value=pool):
            await manual_jobs_db.log_jobs_sent(101, [55], bot_id=2, source="onb_preview")
            ins_sql, ins_params = conn.executemany.call_args[0]
            self.assertIn("source", ins_sql)
            self.assertEqual(ins_params, [(101, 55, 2, "onb_preview")])

            # Default excludes onb_preview
            await manual_jobs_db.get_recently_sent_jobs(101, days=3, bot_id=2)
            def_sql = conn.fetch.call_args[0][0]
            self.assertIn("<> 'onb_preview'", def_sql)

            # Explicit include_sources=('feed', 'onb_preview') queries ANY(...)
            await manual_jobs_db.get_recently_sent_jobs(101, days=7, bot_id=2, include_sources=("feed", "onb_preview"))
            inc_sql, _, _, _, inc_arg = conn.fetch.call_args[0]
            self.assertIn("ANY($4::text[])", inc_sql)
            self.assertEqual(inc_arg, ["feed", "onb_preview"])

    async def test_view_job_detail_handles_onb_and_inactive_job_gracefully(self):
        query = MagicMock()
        query.data = "manual_view_77_onb"
        query.answer = AsyncMock()
        query.edit_message_text = AsyncMock()

        update = MagicMock()
        update.callback_query = query
        update.effective_user.id = 101
        context = MagicMock()
        context.bot_data = {"bot_id": 1}

        inactive_job = _make_job(77, is_active=False)
        inactive_job["is_manual"] = True
        with patch("handlers.jobs.get_manual_job_by_id", AsyncMock(return_value=inactive_job)):
            await view_job_detail(update, context)

        query.edit_message_text.assert_awaited_once()
        text_sent = query.edit_message_text.call_args[0][0]
        self.assertIn("removed", text_sent.lower())

    async def test_complete_onboarding_free_path_silent_and_logged(self):
        user_db = _make_user(uid=4242, plan="free")
        preview_job = {**_make_job(88), "_preview_score": 84}

        query = MagicMock()
        query.edit_message_reply_markup = AsyncMock()

        update = MagicMock()
        update.callback_query = query
        update.effective_user.id = 4242
        update.effective_user.first_name = "Test"
        update.effective_user.username = "tester"
        update.message = None

        context = MagicMock()
        context.bot_data = {"bot_id": 2}
        context.user_data = {"selected_skills": ["python", "react"], "location": "both", "experience_level": "1", "role_pref": "fullstack"}
        context.bot = MagicMock()
        context.bot.first_name = "Froncy"
        context.bot.send_message = AsyncMock()

        mock_conn = MagicMock()
        mock_conn.execute = AsyncMock()
        mock_cm = MagicMock()
        mock_cm.__aenter__ = AsyncMock(return_value=mock_conn)
        mock_cm.__aexit__ = AsyncMock(return_value=False)
        mock_pool = MagicMock()
        mock_pool.acquire.return_value = mock_cm

        with (
            patch("handlers.start.set_onboarded", AsyncMock()),
            patch("handlers.start.get_pool", return_value=mock_pool),
            patch("handlers.start.get_user", AsyncMock(return_value=user_db)),
            patch("handlers.start.get_current_pricing", AsyncMock(return_value={"current_price": 149})),
            patch("handlers.start.notify_admin", AsyncMock()),
            patch("db.bots.get_tracked_companies_url", AsyncMock(return_value="https://sheet.test")),
            patch("db.career_sources.get_tracked_companies_summary", AsyncMock(return_value={"count": 534})),
            patch("db.manual_jobs.get_onboarding_preview_jobs", AsyncMock(return_value={"jobs": [preview_job], "buckets": (1, 0, 0), "header_mode": "live"})),
            patch("db.manual_jobs.log_jobs_sent", AsyncMock()) as mock_log_sent,
            patch("handlers.start.settings.ENABLE_FREE_TRIAL", False),
        ):
            await _complete_onboarding(update, context, has_resume=False)

        mock_log_sent.assert_awaited_once_with(4242, [88], bot_id=2, source="onb_preview")
        self.assertEqual(context.bot.send_message.await_count, 2)
        msg1_kwargs = context.bot.send_message.call_args_list[0].kwargs
        msg2_kwargs = context.bot.send_message.call_args_list[1].kwargs
        self.assertTrue(msg1_kwargs["disable_notification"])
        self.assertTrue(msg2_kwargs["disable_notification"])
        self.assertEqual(msg1_kwargs["parse_mode"], "MarkdownV2")
        self.assertEqual(msg2_kwargs["parse_mode"], "MarkdownV2")
        self.assertIn("Profile setup complete", msg1_kwargs["text"])
        self.assertIn("₹149/mo", msg2_kwargs["text"])
        self.assertNotIn("₹99/mo", msg2_kwargs["text"])

    async def test_experience_callback_fallback_with_empty_user_data(self):
        from handlers.start import experience_callback_handler
        user_db = _make_user(uid=8619554269, plan="free")
        user_db["is_onboarded"] = False

        query = MagicMock()
        query.data = "onboard_exp_0"
        query.answer = AsyncMock()
        query.edit_message_reply_markup = AsyncMock()

        update = MagicMock()
        update.callback_query = query
        update.effective_user.id = 8619554269
        update.effective_user.first_name = "Shubham"
        update.effective_user.username = "IamShubhamV2"
        update.message = None

        context = MagicMock()
        context.bot_data = {"bot_id": 1}
        context.user_data = {}  # Simulates lost in-memory ConversationHandler state after restart
        context.bot = MagicMock()
        context.bot.first_name = "Froncy"
        context.bot.send_message = AsyncMock()

        mock_conn = MagicMock()
        mock_conn.execute = AsyncMock()
        mock_cm = MagicMock()
        mock_cm.__aenter__ = AsyncMock(return_value=mock_conn)
        mock_cm.__aexit__ = AsyncMock(return_value=False)
        mock_pool = MagicMock()
        mock_pool.acquire.return_value = mock_cm

        with (
            patch("handlers.start.get_user", AsyncMock(side_effect=[user_db, {**user_db, "is_onboarded": True}, {**user_db, "is_onboarded": True}])),
            patch("handlers.start.update_user_profile", AsyncMock()) as mock_update_prof,
            patch("handlers.start.set_onboarded", AsyncMock()),
            patch("handlers.start.get_pool", return_value=mock_pool),
            patch("handlers.start.get_current_pricing", AsyncMock(return_value={"current_price": 99})),
            patch("handlers.start.notify_admin", AsyncMock()),
            patch("db.bots.get_tracked_companies_url", AsyncMock(return_value=None)),
            patch("db.career_sources.get_tracked_companies_summary", AsyncMock(return_value={"count": 534})),
            patch("db.manual_jobs.get_onboarding_preview_jobs", AsyncMock(return_value={"jobs": [], "buckets": (0, 0, 0), "header_mode": "empty"})),
            patch("handlers.start.settings.ENABLE_FREE_TRIAL", False),
        ):
            await experience_callback_handler(update, context)

        query.answer.assert_awaited_once()
        mock_update_prof.assert_awaited_once_with(8619554269, bot_id=1, experience_level="0", location_pref="all")
        self.assertEqual(context.bot.send_message.await_count, 2)


if __name__ == "__main__":
    unittest.main()
