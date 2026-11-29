"""
QA Tests for RFC-012:
- Instant alert YOE gate, title seniority exceptions, follow override (skill_pct >= 75)
- Non-coding creative title filter & stream=='other' bypass
- Unknown experience_level & min_yoe=None safety
- Shared IST freshness helper (date-only precision, IST midnight boundary, MarkdownV2 escaping, static scan)
"""
import os
import sys
import unittest
from datetime import datetime, timedelta, timezone

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from services.career_sync import should_suppress_push_alert
from utils.helpers import escape_md, format_job_freshness


class TestRFC012(unittest.TestCase):
    def _fresher(self, role="fullstack", exp="0"):
        return {
            "telegram_id": 6776078499,
            "role_pref": role,
            "experience_level": exp,
            "skills": ["react", "python", "sql", "llms", "rag"],
        }

    def test_yoe_gate_blocks_senior_and_allows_junior_and_follow_override(self):
        user = self._fresher()
        # Senior 3-5 YOE blocked
        for yoe in (3, 5):
            r = should_suppress_push_alert(
                user, {"id": 1, "title": "Senior Full Stack Engineer", "min_yoe": yoe, "company_id": 10}, {"skill_pct": 80}
            )
            self.assertIsNotNone(r)
            self.assertIn("yoe_gap", r)

        # Follow override requires skill_pct >= 75 (not total score)
        r_low_skill = should_suppress_push_alert(
            user, {"id": 2, "title": "Senior Backend Engineer", "min_yoe": 5, "company_id": 10}, {"score": 80, "skill_pct": 60}, {10}
        )
        self.assertIsNotNone(r_low_skill)

        r_override = should_suppress_push_alert(
            user, {"id": 3, "title": "Senior Backend Engineer", "min_yoe": 5, "company_id": 10}, {"score": 70, "skill_pct": 75}, {10}
        )
        self.assertIsNone(r_override)

        # 0-1 YOE aligned roles pass
        for title, yoe in [
            ("Software Engineer II, Google Cloud", 1),
            ("Software Engineer-I", 0),
            ("Founding Engineer, AI and Geometry / CAD", 1),
            ("Software Dev Engineer I, Amazon University Talent", 0),
        ]:
            self.assertIsNone(should_suppress_push_alert(user, {"id": 4, "title": title, "min_yoe": yoe}, {"skill_pct": 50}))

    def test_title_seniority_only_when_min_yoe_none_and_exceptions(self):
        user = self._fresher()
        for senior_title in ("Sr. Engineer", "Sr Engineer", "SR. ENGINEER", "Senior Software Engineer"):
            self.assertEqual(
                should_suppress_push_alert(user, {"id": 1, "title": senior_title, "min_yoe": None}, {"skill_pct": 60}),
                "senior_title_unknown_yoe",
            )

        # Allowlist exceptions pass even when min_yoe is None
        for ok_title in ("Lead Generation Intern", "Staff Augmentation Associate", "Principal Component Analysis Engineer"):
            self.assertIsNone(
                should_suppress_push_alert(user, {"id": 2, "title": ok_title, "min_yoe": None}, {"skill_pct": 60})
            )

        # Known min_yoe=1 skips title check
        self.assertIsNone(
            should_suppress_push_alert(user, {"id": 3, "title": "Senior Associate", "min_yoe": 1}, {"skill_pct": 60})
        )

    def test_non_coding_filter_and_creative_developer_survival(self):
        user = self._fresher(role="fullstack")
        for blocked in ("Motion Graphic & Gen AI Artist", "3D Artist", "Video Editor"):
            self.assertEqual(
                should_suppress_push_alert(user, {"id": 1, "title": blocked, "min_yoe": 0}, {"skill_pct": 50}),
                "non_coding_creative_title",
            )

        for allowed in ("Creative Developer — 3D Web", "3D Web Developer"):
            self.assertIsNone(
                should_suppress_push_alert(user, {"id": 2, "title": allowed, "min_yoe": 0}, {"skill_pct": 50})
            )

        # 'other' or None role_pref skips non-coding filter
        user_other = self._fresher(role="other")
        self.assertIsNone(
            should_suppress_push_alert(user_other, {"id": 3, "title": "Motion Graphic & Gen AI Artist", "min_yoe": 0}, {"skill_pct": 50})
        )

    def test_unknown_experience_level_does_not_raise(self):
        for exp in (None, "", "unknown_bucket"):
            u = self._fresher(exp=exp)
            self.assertIsNone(
                should_suppress_push_alert(u, {"id": 1, "title": "Senior Engineer", "min_yoe": 5}, {"skill_pct": 60})
            )

    def test_freshness_date_only_ist_boundaries_and_escaping(self):
        # None posted_at -> "Detected just now"
        self.assertEqual(format_job_freshness(None), "Detected just now")

        # Amazon date-only (Nov 25 00:00 UTC = Nov 25 05:30 IST), checked at Nov 25 12:32 IST (07:02 UTC)
        posted_utc = datetime(2026, 11, 25, 0, 0, tzinfo=timezone.utc)
        seen_utc = datetime(2026, 11, 25, 7, 1, tzinfo=timezone.utc)
        now_utc = datetime(2026, 11, 25, 7, 2, tzinfo=timezone.utc)
        res = format_job_freshness(posted_utc, first_seen_at=seen_utc, precision="date", now_utc=now_utc)
        self.assertEqual(res, "Posted Today · detected just now")
        self.assertNotIn("ago", res)

        # IST midnight boundary:
        # 18:29 UTC on Nov 25 = 23:59 IST on Nov 25 (still Today!)
        now_2359_ist = datetime(2026, 11, 25, 18, 29, tzinfo=timezone.utc)
        self.assertEqual(
            format_job_freshness(posted_utc, precision="date", now_utc=now_2359_ist),
            "Posted Today",
        )
        # 18:31 UTC on Nov 25 = 00:01 IST on Nov 26 (now Nov 25!)
        now_0001_ist = datetime(2026, 11, 25, 18, 31, tzinfo=timezone.utc)
        self.assertEqual(
            format_job_freshness(posted_utc, precision="date", now_utc=now_0001_ist),
            "Posted Nov 25",
        )

        # Local-midnight-as-UTC (18:30 UTC on Nov 25 = 00:00 IST on Nov 26)
        local_mid_utc = datetime(2026, 11, 25, 18, 30, tzinfo=timezone.utc)
        now_nov26_morning = datetime(2026, 11, 26, 4, 0, tzinfo=timezone.utc)
        self.assertEqual(
            format_job_freshness(local_mid_utc, precision="date", now_utc=now_nov26_morning),
            "Posted Today",
        )

        # MarkdownV2 escaping check
        escaped = escape_md("Posted Today · (detected) - v1.0")
        self.assertIn(r"\(", escaped)
        self.assertIn(r"\)", escaped)
        self.assertIn(r"\.", escaped)
        self.assertIn(r"\-", escaped)

    def test_no_inline_ago_formatting_outside_helpers(self):
        root = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
        for rel in ("services/career_sync.py", "utils/messages.py"):
            with open(os.path.join(root, rel), "r", encoding="utf-8") as f:
                content = f.read()
            self.assertNotIn("h ago", content, f"Inline 'h ago' found in {rel}")
            self.assertNotIn("d ago", content, f"Inline 'd ago' found in {rel}")


if __name__ == "__main__":
    unittest.main()
