"""
Tests for RFC-016 Release A (Part 2): Verifiable Speed Telemetry, Privacy Gate,
Precision-Safe Detection Fallback, Shared Paid Plans & [FeedTiming] Logging.
"""
import os
import sys
import unittest
from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock, MagicMock, patch

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

import db.tracker as tracker_db
from utils.helpers import INSTANT_ALERT_ELIGIBLE_PLANS
from utils.messages import format_daily_feed_message, format_digest_timing_line


class TestSpeedTelemetryQueries(unittest.IsolatedAsyncioTestCase):
    async def test_pro_earliest_sent_map_sql_privacy_and_fallback(self):
        now = datetime(2026, 12, 8, 3, 30, tzinfo=timezone.utc)
        earliest_ts = now - timedelta(hours=6)

        conn = MagicMock()
        conn.fetch = AsyncMock(return_value=[{"job_id": 101, "earliest_sent_at": earliest_ts}])
        cm = MagicMock()
        cm.__aenter__ = AsyncMock(return_value=conn)
        cm.__aexit__ = AsyncMock(return_value=False)
        pool = MagicMock()
        pool.acquire.return_value = cm

        with patch.object(tracker_db, "get_pool", return_value=pool):
            sent_map = await tracker_db.get_pro_earliest_sent_map([101, 102], min_hours_prior=2.0, min_pro_users=2)
            cnt = await tracker_db.count_pro_delivered_jobs([101, 102], min_hours_prior=2.0, min_pro_users=2)

        self.assertEqual(sent_map, {101: earliest_ts})
        self.assertEqual(cnt, 1)

        sql = conn.fetch.await_args.args[0]
        args = conn.fetch.await_args.args[1:]
        self.assertIn("JOIN users u ON s.telegram_id = u.telegram_id", sql)
        self.assertIn("GROUP BY s.job_id", sql)
        self.assertIn("COUNT(DISTINCT s.telegram_id) >= $3", sql)
        self.assertIn("MIN(s.sent_at) <=", sql)
        self.assertEqual(args[0], [101, 102])
        self.assertEqual(args[1], list(INSTANT_ALERT_ELIGIBLE_PLANS))
        self.assertEqual(args[2], 2)
        self.assertEqual(args[3], 2.0)

        # DB failure never crashes digest delivery
        pool.acquire.side_effect = RuntimeError("db timeout")
        with patch.object(tracker_db, "get_pool", return_value=pool):
            self.assertEqual(await tracker_db.get_pro_earliest_sent_map([101]), {})
            self.assertEqual(await tracker_db.count_pro_delivered_jobs([101]), 0)

    async def test_privacy_threshold_1_vs_2_users_and_under_2h_cutoff(self):
        # Simulate the SQL HAVING semantics cleanly across 3 jobs:
        # Job 1: only 1 distinct Pro user (5h ago) -> excluded by min_pro_users=2
        # Job 2: 2 distinct Pro users (4h ago & 1h ago) -> included (MIN=4h >= 2h)
        # Job 3: 2 distinct Pro users (1.5h ago & 0.5h ago) -> excluded (MIN=1.5h < 2h)
        now = datetime(2026, 12, 8, 9, 0, tzinfo=timezone.utc)
        rows = [
            {"job_id": 1, "telegram_id": 1001, "plan": "pro", "sent_at": now - timedelta(hours=5)},
            {"job_id": 2, "telegram_id": 1001, "plan": "pro", "sent_at": now - timedelta(hours=4)},
            {"job_id": 2, "telegram_id": 1002, "plan": "trial", "sent_at": now - timedelta(hours=1)},
            {"job_id": 3, "telegram_id": 1001, "plan": "pro", "sent_at": now - timedelta(hours=1, minutes=30)},
            {"job_id": 3, "telegram_id": 1002, "plan": "pro", "sent_at": now - timedelta(minutes=30)},
        ]

        async def _eval_query(sql, jids, eligible_plans, min_users, min_hrs):
            cutoff = now - timedelta(hours=min_hrs)
            grouped = {}
            for r in rows:
                if r["job_id"] in jids and r["plan"] in eligible_plans:
                    grouped.setdefault(r["job_id"], []).append(r)
            out = []
            for jid, grp in grouped.items():
                distinct_u = {r["telegram_id"] for r in grp}
                earliest = min(r["sent_at"] for r in grp)
                if len(distinct_u) >= min_users and earliest <= cutoff:
                    out.append({"job_id": jid, "earliest_sent_at": earliest})
            return out

        conn = MagicMock()
        conn.fetch = AsyncMock(side_effect=_eval_query)
        cm = MagicMock()
        cm.__aenter__ = AsyncMock(return_value=conn)
        cm.__aexit__ = AsyncMock(return_value=False)
        pool = MagicMock()
        pool.acquire.return_value = cm

        with patch.object(tracker_db, "get_pool", return_value=pool):
            sent_map = await tracker_db.get_pro_earliest_sent_map([1, 2, 3], min_hours_prior=2.0, min_pro_users=2)

        self.assertNotIn(1, sent_map)  # 1 Pro user -> suppressed for privacy
        self.assertIn(2, sent_map)     # 2 Pro/Trial users, earliest 4h -> allowed
        self.assertNotIn(3, sent_map)  # 2 Pro users, both < 2h -> suppressed


class TestSpeedTimingFormatting(unittest.TestCase):
    def setUp(self):
        self.now = datetime(2026, 12, 8, 3, 30, tzinfo=timezone.utc)

    def test_pro_alert_timing_and_precision_rules(self):
        # 1. Pro alert map >= 2h -> exact wording "Pro members were alerted Xh earlier"
        job_gh = {
            "id": 10,
            "source_provider": "GREENHOUSE",
            "posted_at_precision": "datetime",
            "first_seen_at": self.now - timedelta(hours=8),
        }
        txt, kind = format_digest_timing_line(
            job_gh,
            pro_sent_map={10: self.now - timedelta(hours=6)},
            now_utc=self.now,
        )
        self.assertEqual(kind, "pro_alert")
        self.assertEqual(txt, "⚡ Pro members were alerted 6h earlier")
        self.assertNotIn("Sent to Pro", txt)

        # Under 2h Pro alert -> falls back cleanly (e.g., datetime detected 8h if eligible, or None if <2h)
        txt_under, kind_under = format_digest_timing_line(
            {**job_gh, "first_seen_at": self.now - timedelta(hours=1)},
            pro_sent_map={10: self.now - timedelta(hours=1)},
            now_utc=self.now,
        )
        self.assertIsNone(txt_under)
        self.assertIsNone(kind_under)

        # 2. Datetime precision without pro_sent_map -> "Detected Xh before this digest"
        txt_det, kind_det = format_digest_timing_line(job_gh, pro_sent_map={}, now_utc=self.now)
        self.assertEqual(kind_det, "detected")
        self.assertEqual(txt_det, "🕒 Detected 8h before this digest")

        # 3. Date precision (e.g. Workday) NEVER shows detection hours even with old first_seen_at
        job_wd = {
            "id": 11,
            "source_provider": "WORKDAY",
            "posted_at_precision": "date",
            "first_seen_at": self.now - timedelta(hours=9),
        }
        self.assertEqual(format_digest_timing_line(job_wd, pro_sent_map={}, now_utc=self.now), (None, None))

        # 4. Missing first_seen_at never raises
        job_missing = {"id": 12, "source_provider": "GREENHOUSE", "first_seen_at": None}
        self.assertEqual(format_digest_timing_line(job_missing, pro_sent_map={}, now_utc=self.now), (None, None))

    def test_free_feed_renders_timing_and_logs_without_pii(self):
        from loguru import logger as loguru_logger

        user_free = {"telegram_id": 999, "skills": ["react", "typescript"], "experience_level": "1", "role_pref": "frontend"}
        jobs = [
            {
                "id": i,
                "title": f"Senior Frontend & UI Systems Engineer {i} (React/TypeScript)",
                "company": f"Very Long Company Name Private Limited {i}",
                "location": "Bengaluru, Karnataka, India (Hybrid)",
                "skills": ["react", "typescript", "next.js", "tailwind css"],
                "min_yoe": 1,
                "posted_at": self.now - timedelta(hours=6),
                "first_seen_at": self.now - timedelta(hours=5),
                "posted_at_precision": "datetime",
                "source_provider": "GREENHOUSE",
            }
            for i in range(1, 6)
        ]

        captured_logs = []
        sink_id = loguru_logger.add(lambda m: captured_logs.append(str(m)))
        try:
            rendered = format_daily_feed_message(
                jobs,
                "free",
                500,
                user=user_free,
                pro_delivered_count=1,
                pro_sent_map={1: self.now - timedelta(hours=4)},
                now_utc=self.now,
            )
            pro_rendered = format_daily_feed_message(
                jobs,
                "pro",
                500,
                user=user_free,
                pro_sent_map={1: self.now - timedelta(hours=4)},
                now_utc=self.now,
            )
        finally:
            loguru_logger.remove(sink_id)

        self.assertIn("Pro members were alerted 4h earlier", rendered)
        self.assertIn("Detected 5h before this digest", rendered)
        self.assertLessEqual(len(rendered), 4096)

        # Pro feed doesn't render free timing lines
        self.assertNotIn("Pro members were alerted", pro_rendered)
        self.assertNotIn("before this digest", pro_rendered)

        # Aggregate [FeedTiming] log emitted with no PII or titles
        timing_logs = [m for m in captured_logs if "[FeedTiming]" in m]
        self.assertEqual(len(timing_logs), 1)
        self.assertIn("pro_alert=1 detected=4", timing_logs[0])
        self.assertNotIn("999", timing_logs[0])
        self.assertNotIn("Frontend", timing_logs[0])


if __name__ == "__main__":
    unittest.main()
