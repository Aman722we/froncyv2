"""
Tests for fixed 24h Daily Feed edition (9:00 AM -> 9:00 AM IST) snapshot & Viewed/Applied indicators.
"""
import os
import sys
import unittest
from datetime import date, datetime, timedelta, timezone
from unittest.mock import AsyncMock, MagicMock, patch

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

import db.manual_jobs as manual_jobs_db
import handlers.jobs as jobs_handler
from utils.messages import format_daily_feed_message


IST = timezone(timedelta(hours=5, minutes=30))


def _make_job(jid: int, title: str = "Backend Engineer", company: str = "Acme") -> dict:
    now = datetime.now(timezone.utc)
    return {
        "id": jid,
        "title": title,
        "company": company,
        "company_id": 100 + jid,
        "location": "Bengaluru, India",
        "workplace_type": "Hybrid",
        "skills": ["python", "postgresql"],
        "min_yoe": 0,
        "salary": "18 LPA",
        "url": f"https://example.com/jobs/{jid}",
        "posted_at": now - timedelta(hours=3),
        "first_seen_at": now - timedelta(hours=3),
        "posted_at_precision": "datetime",
        "source_provider": "GREENHOUSE",
        "is_active": True,
        "is_manual": True,
        "is_aggregator": False,
    }


def _make_user(uid: int = 101) -> dict:
    return {
        "telegram_id": uid,
        "bot_id": 1,
        "is_onboarded": True,
        "skills": ["python", "postgresql"],
        "location_pref": "all",
        "experience_level": "1",
        "batch_year": None,
        "role_pref": "backend",
        "plan": "free",
    }


class TestDailyEditionWindow(unittest.TestCase):
    def test_window_rotates_at_9am_ist(self):
        # 2026-12-07 08:59 IST -> still belongs to 2026-12-06 edition
        before_9 = datetime(2026, 12, 7, 8, 59, tzinfo=IST).astimezone(timezone.utc)
        ed_before, start_before, next_before = manual_jobs_db.get_daily_edition_window(before_9)
        self.assertEqual(ed_before, date(2026, 12, 6))
        self.assertEqual(start_before.astimezone(IST), datetime(2026, 12, 6, 9, 0, tzinfo=IST))
        self.assertEqual(next_before.astimezone(IST), datetime(2026, 12, 7, 9, 0, tzinfo=IST))

        # 2026-12-07 09:00 IST -> switches to 2026-12-07 edition
        at_9 = datetime(2026, 12, 7, 9, 0, tzinfo=IST).astimezone(timezone.utc)
        ed_at, start_at, next_at = manual_jobs_db.get_daily_edition_window(at_9)
        self.assertEqual(ed_at, date(2026, 12, 7))
        self.assertEqual(start_at.astimezone(IST), datetime(2026, 12, 7, 9, 0, tzinfo=IST))
        self.assertEqual(next_at.astimezone(IST), datetime(2026, 12, 8, 9, 0, tzinfo=IST))

        # 2026-12-08 02:30 IST (past midnight UTC/IST, before 9 AM) -> still 2026-12-07
        late_night = datetime(2026, 12, 8, 2, 30, tzinfo=IST).astimezone(timezone.utc)
        ed_late, _, _ = manual_jobs_db.get_daily_edition_window(late_night)
        self.assertEqual(ed_late, date(2026, 12, 7))


class TestDailyFeedSnapshotDBAndReplay(unittest.IsolatedAsyncioTestCase):
    async def test_snapshot_preserves_saved_order_and_drops_closed_jobs(self):
        job_20 = _make_job(20, title="Second Ranked")
        job_10 = _make_job(10, title="First Ranked")

        conn = MagicMock()
        conn.fetchrow = AsyncMock(return_value={"job_ids": [10, 99, 20]})
        # DB returns unsorted rows with closed job 99 absent (is_active=TRUE filter)
        conn.fetch = AsyncMock(return_value=[job_20, job_10])
        cm = MagicMock()
        cm.__aenter__ = AsyncMock(return_value=conn)
        cm.__aexit__ = AsyncMock(return_value=False)
        pool = MagicMock()
        pool.acquire.return_value = cm

        with patch.object(manual_jobs_db, "get_pool", return_value=pool):
            jobs = await manual_jobs_db.get_daily_feed_snapshot(101, bot_id=1)

        self.assertIsNotNone(jobs)
        self.assertEqual([j["id"] for j in jobs], [10, 20])
        self.assertTrue(all(j["is_manual"] for j in jobs))

    async def test_snapshot_returns_none_if_all_saved_jobs_closed(self):
        conn = MagicMock()
        conn.fetchrow = AsyncMock(return_value={"job_ids": [10, 20]})
        conn.fetch = AsyncMock(return_value=[])
        cm = MagicMock()
        cm.__aenter__ = AsyncMock(return_value=conn)
        cm.__aexit__ = AsyncMock(return_value=False)
        pool = MagicMock()
        pool.acquire.return_value = cm

        with patch.object(manual_jobs_db, "get_pool", return_value=pool):
            jobs = await manual_jobs_db.get_daily_feed_snapshot(101, bot_id=1)

        self.assertIsNone(jobs)

    async def test_daily_feed_command_freezes_and_replays_with_viewed_applied_badges(self):
        user = _make_user(uid=101)
        job1 = _make_job(10, title="Frontend Engineer", company="Razorpay")
        job2 = _make_job(20, title="Backend Engineer", company="Zerodha")

        state = {"saved_ids": None, "seen_ids": [], "applied_ids": [20]}

        async def _fake_get_seen(uid, bot_id=1):
            return list(state["seen_ids"])

        async def _fake_get_snapshot(uid, bot_id=1, now_utc=None):
            if state["saved_ids"] is None:
                return None
            by_id = {10: job1, 20: job2}
            return [by_id[jid] for jid in state["saved_ids"] if jid in by_id]

        async def _fake_save_snapshot(uid, job_ids, bot_id=1, now_utc=None, overwrite=False):
            state["saved_ids"] = list(job_ids)

        conn = MagicMock()
        conn.fetch = AsyncMock(side_effect=lambda *a, **kw: [{"job_id": jid} for jid in state["applied_ids"]])
        cm = MagicMock()
        cm.__aenter__ = AsyncMock(return_value=conn)
        cm.__aexit__ = AsyncMock(return_value=False)
        pool = MagicMock()
        pool.acquire.return_value = cm

        log_sent_mock = AsyncMock()
        legacy_selector_mock = AsyncMock(return_value=[job1, job2])

        # 1) Initial /daily_feed open (no snapshot yet)
        update1 = MagicMock()
        update1.effective_user.id = 101
        update1.callback_query = None
        update1.message.reply_text = AsyncMock()
        ctx = MagicMock()
        ctx.bot_data = {"bot_id": 1}

        with patch("handlers.jobs.get_user", AsyncMock(return_value=user)), \
             patch("handlers.jobs.get_pool", return_value=pool), \
             patch("db.manual_jobs.get_seen_jobs", side_effect=_fake_get_seen), \
             patch("db.manual_jobs.count_manual_jobs", AsyncMock(return_value=50)), \
             patch("db.manual_jobs.count_new_jobs_since", AsyncMock(return_value={"total": 2, "remote": 0})), \
             patch("db.company_prefs.get_user_company_prefs", AsyncMock(return_value=(set(), set()))), \
             patch("db.manual_jobs.get_daily_feed_snapshot", side_effect=_fake_get_snapshot), \
             patch("db.manual_jobs.save_daily_feed_snapshot", side_effect=_fake_save_snapshot), \
             patch("db.manual_jobs.get_personalized_manual_jobs", legacy_selector_mock), \
             patch("db.manual_jobs.get_manual_jobs", AsyncMock(return_value=[])), \
             patch("db.manual_jobs.log_jobs_sent", log_sent_mock), \
             patch("db.tracker.count_pro_delivered_jobs", AsyncMock(return_value=0)):
            await jobs_handler.daily_feed_command(update1, ctx)

        self.assertEqual(state["saved_ids"], [10, 20])
        log_sent_mock.assert_awaited_once_with(101, [10, 20], bot_id=1, source="feed")
        first_msg = update1.message.reply_text.await_args.args[0]
        self.assertIn("Razorpay", first_msg)
        self.assertIn("Zerodha", first_msg)
        self.assertIn("9:00 AM IST", first_msg)
        self.assertIn("Applied", first_msg)
        self.assertNotIn("Viewed", first_msg)

        # 2) User clicks job 10 (marked seen), then taps Back to Feed (menu_daily)
        state["seen_ids"].append(10)
        log_sent_mock.reset_mock()
        legacy_selector_mock.reset_mock()

        update2 = MagicMock()
        update2.effective_user.id = 101
        update2.callback_query = MagicMock()
        update2.callback_query.answer = AsyncMock()
        update2.callback_query.edit_message_text = AsyncMock()

        with patch("handlers.jobs.get_user", AsyncMock(return_value=user)), \
             patch("handlers.jobs.get_pool", return_value=pool), \
             patch("db.manual_jobs.get_seen_jobs", side_effect=_fake_get_seen), \
             patch("db.manual_jobs.count_manual_jobs", AsyncMock(return_value=50)), \
             patch("db.manual_jobs.count_new_jobs_since", AsyncMock(return_value={"total": 2, "remote": 0})), \
             patch("db.company_prefs.get_user_company_prefs", AsyncMock(return_value=(set(), set()))), \
             patch("db.manual_jobs.get_daily_feed_snapshot", side_effect=_fake_get_snapshot), \
             patch("db.manual_jobs.save_daily_feed_snapshot", side_effect=_fake_save_snapshot), \
             patch("db.manual_jobs.get_personalized_manual_jobs", legacy_selector_mock), \
             patch("db.manual_jobs.get_manual_jobs", AsyncMock(return_value=[])), \
             patch("db.manual_jobs.log_jobs_sent", log_sent_mock), \
             patch("db.tracker.count_pro_delivered_jobs", AsyncMock(return_value=0)):
            await jobs_handler.daily_feed_command(update2, ctx)

        # Replay neither re-runs job selector nor re-logs sent cooldowns
        legacy_selector_mock.assert_not_awaited()
        log_sent_mock.assert_not_awaited()
        replay_msg = update2.callback_query.edit_message_text.await_args.args[0]
        self.assertIn("Razorpay", replay_msg)
        self.assertIn("Zerodha", replay_msg)
        self.assertIn("Viewed", replay_msg)
        self.assertIn("Applied", replay_msg)

    def test_format_daily_feed_viewed_and_applied_markers(self):
        user = _make_user(uid=1)
        j1 = _make_job(1, title="Role One", company="CoOne")
        j2 = _make_job(2, title="Role Two", company="CoTwo")
        text = format_daily_feed_message(
            [j1, j2],
            "free",
            10,
            user=user,
            applied_job_ids={2},
            viewed_job_ids={1, 2},
        )
        self.assertIn("👀 *Viewed*", text)
        self.assertIn("✅ *Applied*", text)
        self.assertIn("9:00 AM IST", text)


if __name__ == "__main__":
    unittest.main()
