"""
Tests for RFC-015 Release 1: Daily Digest Quality Gates, Location Pref Table,
Universal YOE Gap, Freshservice Marker, Fair Repeat Cap, Safe Logging & Feature Flag.
"""
import os
import sys
import unittest
from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock, MagicMock, patch

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from config import settings
import db.manual_jobs as manual_jobs_db
import services.scheduler as scheduler_mod
from services.career_sync import should_suppress_push_alert
from utils.constants import get_missing_title_tech
from utils.geo_classifier import matches_user_location_pref
from utils.messages import MATCH_EXP_GAP_CAP, format_daily_feed_message


def _make_job(
    jid: int,
    title: str = "Backend Engineer",
    company: str = "Acme",
    location: str = "Bengaluru, India",
    workplace_type: str = "Hybrid",
    skills: list[str] | None = None,
    min_yoe: int | None = 1,
    age_hours: float = 4.0,
    is_aggregator: bool = False,
    company_id: int = 100,
    now_utc: datetime | None = None,
) -> dict:
    ref = now_utc or datetime(2026, 12, 7, 10, 0, tzinfo=timezone.utc)
    ts = ref - timedelta(hours=age_hours)
    return {
        "id": jid,
        "title": title,
        "company": company,
        "company_id": company_id,
        "location": location,
        "workplace_type": workplace_type,
        "skills": skills if skills is not None else ["python", "postgresql", "rest apis"],
        "min_yoe": min_yoe,
        "salary": "20 LPA",
        "posted_at": ts,
        "first_seen_at": ts,
        "posted_at_precision": "datetime",
        "source_provider": "GREENHOUSE",
        "is_active": True,
        "is_manual": True,
        "is_aggregator": is_aggregator,
    }


def _make_user(
    uid: int = 101,
    role_pref: str = "fullstack",
    exp: str = "2",
    loc_pref: str = "all",
    skills: list[str] | None = None,
    plan: str = "free",
) -> dict:
    return {
        "telegram_id": uid,
        "bot_id": 1,
        "role_pref": role_pref,
        "experience_level": exp,
        "location_pref": loc_pref,
        "batch_year": None,
        "skills": skills if skills is not None else ["python", "java", "react", "postgresql", "sql", "rest apis", "pytorch", "tensorflow", "r"],
        "plan": plan,
        "alert_time": "09:00",
        "silent_night_mode": False,
    }


class TestRFC015RulesAndGates(unittest.TestCase):
    def setUp(self):
        self.now = datetime(2026, 12, 7, 10, 0, tzinfo=timezone.utc)

    def test_constants_and_gate3_link(self):
        self.assertLessEqual(settings.DIGEST_MIN_SCORE, MATCH_EXP_GAP_CAP)
        self.assertEqual(settings.DIGEST_MIN_SCORE, 45)
        self.assertEqual(MATCH_EXP_GAP_CAP, 45)
        self.assertEqual(settings.DIGEST_MIN_ROLE_ALIGNMENT, 40)

    def test_universal_yoe_gate_for_2yoe_and_fresher_and_edge_cases(self):
        u_2y = _make_user(exp="2")
        u_0y = _make_user(exp="0")
        u_5plus = _make_user(exp="5_plus")
        u_unknown = _make_user(exp="")

        # Sample #14-#19 (min_yoe 5..18 for 2-YOE user) -> ALL suppressed
        for yoe_req, title in [
            (18, "Senior Manager - Data Architecture"),
            (12, "Senior Data Architect"),
            (5, "Lead Software Engineer"),
            (5, "Senior Software Engineer"),
            (8, "Lead Software Engineer"),
        ]:
            job = _make_job(14, title=title, min_yoe=yoe_req, now_utc=self.now)
            reason = should_suppress_push_alert(u_2y, job, {"skill_pct": 60, "missing_title_tech": []}, set())
            self.assertIsNotNone(reason, f"Expected suppression for min_yoe={yoe_req} on 2-YOE user")

        # Sample #20 (min_yoe=4 for 2-YOE user, gap=2) -> PASSES
        job_20 = _make_job(20, title="Senior Software Engineer", min_yoe=4, now_utc=self.now)
        self.assertIsNone(should_suppress_push_alert(u_2y, job_20, {"skill_pct": 60, "missing_title_tech": []}, set()))

        # Sample #1, #2, #5-#8 (min_yoe=2 for 0-YOE fresher, gap=2) -> PASSES
        job_fresher_stretch = _make_job(1, title="Software Engineer", min_yoe=2, now_utc=self.now)
        self.assertIsNone(should_suppress_push_alert(u_0y, job_fresher_stretch, {"skill_pct": 60, "missing_title_tech": []}, set()))

        # 5_plus user + unknown min_yoe Senior title -> NOT falsely suppressed; unknown exp never suppresses
        job_unk_yoe = _make_job(30, title="Senior Backend Engineer", min_yoe=None, now_utc=self.now)
        self.assertIsNone(should_suppress_push_alert(u_5plus, job_unk_yoe, {"skill_pct": 80, "missing_title_tech": []}, set()))
        self.assertIsNone(should_suppress_push_alert(u_unknown, _make_job(31, min_yoe=12, now_utc=self.now), {"skill_pct": 80, "missing_title_tech": []}, set()))

    def test_freshservice_title_tech_and_unknown_safety(self):
        self.assertEqual(get_missing_title_tech(["python", "react"], "Freshservice Engineer"), ["freshservice"])
        self.assertEqual(get_missing_title_tech(["freshservice", "python"], "Freshservice Engineer"), [])
        self.assertEqual(get_missing_title_tech(["python"], "Quantum Widgeteer"), [])

    def test_location_pref_table_word_boundaries(self):
        jp_sg = _make_job(1, location="Japan, Singapore", workplace_type="On-site")
        rem_us = _make_job(2, location="Remote, US", workplace_type="Remote")
        rem_global = _make_job(3, location="Remote", workplace_type="Remote")
        blr_onsite = _make_job(4, location="Bengaluru, India", workplace_type="On-site")

        for pref in ("remote", "onsite", "hybrid", "india", "both", "all"):
            self.assertFalse(matches_user_location_pref(pref, jp_sg), f"Japan/SG should fail {pref}")
            self.assertFalse(matches_user_location_pref(pref, rem_us), f"Remote, US should fail {pref}")

        self.assertTrue(matches_user_location_pref("remote", rem_global))
        self.assertTrue(matches_user_location_pref("both", rem_global))
        self.assertTrue(matches_user_location_pref("all", rem_global))
        self.assertFalse(matches_user_location_pref("remote", blr_onsite))
        self.assertTrue(matches_user_location_pref("india", blr_onsite))
        self.assertTrue(matches_user_location_pref("all", blr_onsite))

    def test_floor_45_rejects_42_admits_45_and_aggregator_frozen_follow(self):
        user = _make_user(exp="0", skills=["python", "java", "react", "rest apis", "postgresql"])
        # Active follow is ONLY company_id=200; frozen follow company_id=300 is NOT in active_follows
        active_follows = {200}

        good_45 = _make_job(1, title="Software Engineer", min_yoe=2, company_id=101, skills=["java", "react", "postgresql", "rest apis"], now_utc=self.now)
        weak_42 = _make_job(2, title="Software Engineer", min_yoe=2, company_id=102, skills=["go", "scala", "rust", "c++", "elixir"], age_hours=120, now_utc=self.now)
        agg_unfollowed = _make_job(3, title="Fullstack Engineer", min_yoe=0, company="Jobgether", company_id=54, is_aggregator=True, now_utc=self.now)
        agg_frozen = _make_job(4, title="Fullstack Engineer", min_yoe=0, company="FrozenAgg", company_id=300, is_aggregator=True, now_utc=self.now)
        agg_followed = _make_job(5, title="Fullstack Engineer", min_yoe=0, company="ActiveAgg", company_id=200, is_aggregator=True, now_utc=self.now)
        seen_recent = _make_job(6, title="Fresh Match", min_yoe=0, company_id=103, skills=["python", "react", "postgresql"], age_hours=3, now_utc=self.now)

        pool = [good_45, weak_42, agg_unfollowed, agg_frozen, agg_followed, seen_recent]
        res = manual_jobs_db._select_digest_candidates_sync(
            user=user,
            all_jobs=pool,
            excluded_ids={6},
            active_follows=active_follows,
            now_utc=self.now,
            max_age_days=7.0,
            min_role_alignment=40,
            min_score=45,
        )
        kept_ids = [j["id"] for j in res["jobs"]]
        self.assertIn(1, kept_ids)       # Gate-3 capped 45 stretch role passes
        self.assertIn(5, kept_ids)       # Active follow overrides aggregator
        self.assertNotIn(2, kept_ids)    # Natural <45 rejected
        self.assertNotIn(3, kept_ids)    # Unfollowed aggregator rejected
        self.assertNotIn(4, kept_ids)    # Frozen follow does NOT override aggregator
        self.assertNotIn(6, kept_ids)    # Excluded already-seen job dropped
        # matched_new_24h excludes already-seen job#6 (only 1 and 5 are <24h and unseen)
        self.assertEqual(res["matched_new_24h"], 2)

    def test_repeat_cap_small_batches_lone_user_and_fair_40pct_cap(self):
        shared_job = _make_job(8176, title="Software Engineer", min_yoe=0, company="Deliveroo")
        backup_job = _make_job(8177, title="Backend Engineer", min_yoe=0, company="Razorpay")

        # Lone user (N=1) and 2-user batch (N=2) never lose their match
        for n_users in (1, 2):
            entries = [
                {
                    "user": _make_user(uid=i),
                    "bot_id": 1,
                    "limit": 5,
                    "follows": set(),
                    "candidates": [{**shared_job, "_match_score": 80, "_is_followed": False}],
                }
                for i in range(1, n_users + 1)
            ]
            out = scheduler_mod._apply_digest_repeat_cap(entries, max_share=0.40, today_str="2026-12-07")
            for i in range(1, n_users + 1):
                self.assertEqual([j["id"] for j in out[(i, 1)]], [8176])

        # 10-user batch (40% cap = 4): users with only 1 job bypass cap; users with backup >= 2 get capped fairly
        entries10 = []
        for i in range(1, 11):
            cands = [{**shared_job, "_match_score": 60 + i, "_is_followed": False}]
            if i <= 8:  # 8 users also have a backup job; users 9 & 10 only have shared_job (1 total)
                cands.append({**backup_job, "_match_score": 55, "_is_followed": False})
                cands.append({**_make_job(9000 + i), "_match_score": 50, "_is_followed": False})
            entries10.append({"user": _make_user(uid=i), "bot_id": 1, "limit": 5, "follows": set(), "candidates": cands})

        out10 = scheduler_mod._apply_digest_repeat_cap(entries10, max_share=0.40, today_str="2026-12-07")
        count_8176 = sum(1 for jobs in out10.values() for j in jobs if j["id"] == 8176)
        self.assertLessEqual(count_8176, 6)  # 4 capped winners + 2 protected 1-job users (users 9 & 10)
        self.assertEqual([j["id"] for j in out10[(9, 1)]], [8176])
        self.assertEqual([j["id"] for j in out10[(10, 1)]], [8176])


class TestRFC015AsyncSchedulerAndCopy(unittest.IsolatedAsyncioTestCase):
    async def test_scheduler_zero_match_skips_push_and_failed_send_skips_log(self):
        users = [_make_user(uid=1), _make_user(uid=2)]
        job1 = _make_job(501, title="Backend Engineer", now_utc=datetime.now(timezone.utc))

        conn = MagicMock()
        conn.fetch = AsyncMock(return_value=users)
        cm = MagicMock()
        cm.__aenter__ = AsyncMock(return_value=conn)
        cm.__aexit__ = AsyncMock(return_value=False)
        pool = MagicMock()
        pool.acquire.return_value = cm

        async def _fake_candidates(user, **kwargs):
            if user["telegram_id"] == 1:
                return {"jobs": [], "stats": {"raw": 10, "after_age": 5, "after_agg": 5, "after_loc": 5, "after_role": 2, "after_score": 0, "after_suppress": 0, "after_dedupe": 0}, "matched_new_24h": 0}
            return {"jobs": [{**job1, "_match_score": 82, "_is_followed": False}], "stats": {"raw": 10, "after_age": 5, "after_agg": 5, "after_loc": 5, "after_role": 2, "after_score": 1, "after_suppress": 1, "after_dedupe": 1}, "matched_new_24h": 1}

        log_sent_mock = AsyncMock()
        record_outcome_mock = AsyncMock()
        # Simulate send failing (returning None) so user 2 is NOT logged as delivered
        safe_send_mock = AsyncMock(return_value=None)
        fake_bot_app = MagicMock(bot=MagicMock())

        with patch.object(settings, "DIGEST_QUALITY_GATES", True), \
             patch("db.connection.get_pool", return_value=pool), \
             patch("db.manual_jobs.count_manual_jobs", AsyncMock(return_value=100)), \
             patch("db.company_prefs.load_all_active_company_prefs", AsyncMock(return_value=({}, {}))), \
             patch("db.manual_jobs.get_seen_jobs", AsyncMock(return_value=[])), \
             patch("db.manual_jobs.get_digest_candidates", side_effect=_fake_candidates), \
             patch("db.manual_jobs.log_jobs_sent", log_sent_mock), \
             patch("db.users.record_digest_delivery_outcome", record_outcome_mock), \
             patch("db.tracker.count_pro_delivered_jobs", AsyncMock(return_value=0)), \
             patch("utils.safe_send.safe_send_message", safe_send_mock), \
             patch.object(scheduler_mod, "_bot_app", fake_bot_app):
            await scheduler_mod._send_daily_alerts()

        # User 1 (0 matches) skipped push entirely; safe_send called ONLY once (for user 2)
        self.assertEqual(safe_send_mock.await_count, 1)
        self.assertEqual(safe_send_mock.await_args.kwargs["chat_id"], 2)
        # Because send failed, log_jobs_sent was NEVER called
        log_sent_mock.assert_not_awaited()
        # Only user 1 recorded empty digest
        record_outcome_mock.assert_awaited_once_with(1, 1, 0)

    async def test_scheduler_flag_off_reproduces_legacy_and_headers(self):
        user1 = _make_user(uid=10)
        legacy_job = _make_job(701, title="Legacy Job")
        conn = MagicMock()
        conn.fetch = AsyncMock(return_value=[user1])
        cm = MagicMock()
        cm.__aenter__ = AsyncMock(return_value=conn)
        cm.__aexit__ = AsyncMock(return_value=False)
        pool = MagicMock()
        pool.acquire.return_value = cm

        legacy_mock = AsyncMock(return_value=[legacy_job])
        gated_mock = AsyncMock()
        safe_send_mock = AsyncMock(return_value=True)
        fake_bot_app = MagicMock(bot=MagicMock())

        with patch.object(settings, "DIGEST_QUALITY_GATES", False), \
             patch("db.connection.get_pool", return_value=pool), \
             patch("db.manual_jobs.count_manual_jobs", AsyncMock(return_value=100)), \
             patch("db.manual_jobs.count_new_jobs_since", AsyncMock(return_value={"total": 3, "remote": 1})), \
             patch("db.company_prefs.load_all_active_company_prefs", AsyncMock(return_value=({}, {}))), \
             patch("db.manual_jobs.get_personalized_manual_jobs", legacy_mock), \
             patch("db.manual_jobs.get_digest_candidates", gated_mock), \
             patch("db.tracker.count_pro_delivered_jobs", AsyncMock(return_value=0)), \
             patch("utils.safe_send.safe_send_message", safe_send_mock), \
             patch.object(scheduler_mod, "_bot_app", fake_bot_app):
            await scheduler_mod._send_daily_alerts()

        legacy_mock.assert_awaited_once()
        gated_mock.assert_not_awaited()
        # Legacy header remains unchanged when flag is off
        sent_text = safe_send_mock.await_args.kwargs["text"]
        self.assertIn("Your Curated Daily Feed", sent_text)

        # When flag is ON, 1-job digest gets count-aware header
        with patch.object(settings, "DIGEST_QUALITY_GATES", True):
            one_msg = format_daily_feed_message([legacy_job], "free", 100, user1, new_jobs={"total": 0, "remote": 0})
            self.assertIn("Today's Top Match", one_msg)
            self.assertNotIn("new job", one_msg)

    async def test_scheduler_logs_delivered_scores_on_success_and_hint_once(self):
        from db.users import consume_zero_digest_hint

        users = [_make_user(uid=77)]
        job1 = _make_job(888, title="Backend Engineer", now_utc=datetime.now(timezone.utc))

        conn = MagicMock()
        conn.fetch = AsyncMock(return_value=users)
        # Mock fetchrow for consume_zero_digest_hint: 1st call returns row (shown once), 2nd returns None
        conn.fetchrow = AsyncMock(side_effect=[{"telegram_id": 77}, None])
        cm = MagicMock()
        cm.__aenter__ = AsyncMock(return_value=conn)
        cm.__aexit__ = AsyncMock(return_value=False)
        pool = MagicMock()
        pool.acquire.return_value = cm

        async def _fake_candidates(user, **kwargs):
            return {
                "jobs": [{**job1, "_match_score": 84, "_is_followed": False}],
                "stats": {"raw": 5, "after_age": 5, "after_agg": 5, "after_loc": 5, "after_role": 2, "after_score": 1, "after_suppress": 1, "after_dedupe": 1},
                "matched_new_24h": 1,
            }

        log_sent_mock = AsyncMock()
        record_outcome_mock = AsyncMock()
        safe_send_mock = AsyncMock(return_value=True)
        fake_bot_app = MagicMock(bot=MagicMock())
        logged_messages = []
        sink_id = scheduler_mod.logger.add(lambda m: logged_messages.append(str(m)))
        try:
            with patch.object(settings, "DIGEST_QUALITY_GATES", True), \
                 patch("db.connection.get_pool", return_value=pool), \
                 patch("db.manual_jobs.count_manual_jobs", AsyncMock(return_value=100)), \
                 patch("db.company_prefs.load_all_active_company_prefs", AsyncMock(return_value=({}, {}))), \
                 patch("db.manual_jobs.get_seen_jobs", AsyncMock(return_value=[])), \
                 patch("db.manual_jobs.get_digest_candidates", side_effect=_fake_candidates), \
                 patch("db.manual_jobs.log_jobs_sent", log_sent_mock), \
                 patch("db.users.record_digest_delivery_outcome", record_outcome_mock), \
                 patch("db.tracker.count_pro_delivered_jobs", AsyncMock(return_value=0)), \
                 patch("utils.safe_send.safe_send_message", safe_send_mock), \
                 patch.object(scheduler_mod, "_bot_app", fake_bot_app):
                await scheduler_mod._send_daily_alerts()
        finally:
            scheduler_mod.logger.remove(sink_id)

        log_sent_mock.assert_awaited_once_with(77, [888], bot_id=1, source="feed")
        record_outcome_mock.assert_awaited_once_with(77, 1, 1)
        self.assertTrue(any("[DigestDelivered] user=77 count=1 scores=[84]" in m for m in logged_messages))

        with patch("db.users.get_pool", return_value=pool):
            self.assertTrue(await consume_zero_digest_hint(77, 1))
            self.assertFalse(await consume_zero_digest_hint(77, 1))

    async def test_scheduler_send_exception_leaves_job_unlogged_for_tomorrow(self):
        users = [_make_user(uid=55)]
        job1 = _make_job(991, title="Backend Engineer", now_utc=datetime.now(timezone.utc))

        conn = MagicMock()
        conn.fetch = AsyncMock(return_value=users)
        cm = MagicMock()
        cm.__aenter__ = AsyncMock(return_value=conn)
        cm.__aexit__ = AsyncMock(return_value=False)
        pool = MagicMock()
        pool.acquire.return_value = cm

        async def _fake_candidates(user, **kwargs):
            return {
                "jobs": [{**job1, "_match_score": 80, "_is_followed": False}],
                "stats": {"raw": 1, "after_age": 1, "after_agg": 1, "after_loc": 1, "after_role": 1, "after_score": 1, "after_suppress": 1, "after_dedupe": 1},
                "matched_new_24h": 1,
            }

        log_sent_mock = AsyncMock()
        safe_send_mock = AsyncMock(side_effect=RuntimeError("telegram network drop"))
        fake_bot_app = MagicMock(bot=MagicMock())

        with patch.object(settings, "DIGEST_QUALITY_GATES", True), \
             patch("db.connection.get_pool", return_value=pool), \
             patch("db.manual_jobs.count_manual_jobs", AsyncMock(return_value=100)), \
             patch("db.company_prefs.load_all_active_company_prefs", AsyncMock(return_value=({}, {}))), \
             patch("db.manual_jobs.get_seen_jobs", AsyncMock(return_value=[])), \
             patch("db.manual_jobs.get_digest_candidates", side_effect=_fake_candidates), \
             patch("db.manual_jobs.log_jobs_sent", log_sent_mock), \
             patch("db.users.record_digest_delivery_outcome", AsyncMock()), \
             patch("db.tracker.count_pro_delivered_jobs", AsyncMock(return_value=0)), \
             patch("utils.safe_send.safe_send_message", safe_send_mock), \
             patch.object(scheduler_mod, "_bot_app", fake_bot_app):
            await scheduler_mod._send_daily_alerts()

        log_sent_mock.assert_not_awaited()


if __name__ == "__main__":
    unittest.main()
