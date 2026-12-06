"""
QA Tests for Settled RFC-014:
- Role-Stream Purity, QA Stream & Conflict Gate
- Dev Title Allowlist vs. Engineering-Word Blocklist Precedence
- Single-Stack Title No-Promote & Fullstack-to-Backend/Frontend Non-Cliff (65% w/ >=1 domain skill)
- Primary Title-Tech Lock (missing_title_tech) on Push Alerts (w/ follow exemption) & Preview (no follow exemption)
- Daily Feed & Browse scoring parity
- companies.is_aggregator exclusion in Onboarding Preview & Free Weekly Samples
- Startup validation of utils/role_rules.json
- Golden-Set precision & invariant verification
"""
import json
import os
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from db.manual_jobs import _score_onboarding_preview_candidates
from services.career_sync import should_suppress_push_alert
from utils.constants import (
    STREAM_TAXONOMY,
    classify_job_streams,
    compute_role_alignment,
    get_missing_title_tech,
    load_role_rules,
    resolve_user_stream,
)
from utils.messages import compute_manual_job_match


class TestRFC014(unittest.TestCase):
    def setUp(self):
        self.now_utc = datetime(2026, 12, 6, 12, 0, tzinfo=timezone.utc)
        self.screenshot_user = {
            "telegram_id": 9001,
            "role_pref": "fullstack",
            "experience_level": "0",
            "location_pref": "both",
            "skills": [
                "Python", "REST APIs", "SQL", "LLMs", "Java", "Data Science",
                "Spring Boot", "Postman", "Machine Learning", "JavaScript",
                "Git", "Flask", "Django", "DSA", "C++",
            ],
        }

    def _job(self, jid=1, **overrides):
        base = {
            "id": jid,
            "title": "Software Engineer",
            "company": "Capco",
            "company_id": 100,
            "is_aggregator": False,
            "role_category": "Software Engineering",
            "skills": ["JavaScript", "Python", "SQL", "Spring Boot"],
            "min_yoe": 0,
            "workplace_type": "On-site",
            "location": "Bengaluru, India",
            "salary": None,
            "posted_at": self.now_utc - timedelta(hours=6),
            "source_type": "CAREER_PAGE",
            "is_active": True,
            "description": "",
        }
        base.update(overrides)
        return base

    def test_screenshot_profile_capco_kept_php_qa_agg_blocked(self):
        capco_fs = self._job(
            jid=101,
            title="Full Stack Engineer",
            company="Capco",
            company_id=10,
            skills=["JavaScript", "Java", "Spring Boot", "SQL", "REST APIs"],
        )
        php_wp_agg = self._job(
            jid=102,
            title="PHP Developer (WordPress)",
            company="Jobgether",
            company_id=54,
            is_aggregator=True,
            skills=["PHP", "WordPress", "HTML", "CSS", "MySQL"],
        )
        php_wp_direct = dict(php_wp_agg, id=103, company="DirectCo", company_id=11, is_aggregator=False)
        qa_capco = self._job(
            jid=104,
            title="QA Testing & Automation",
            company="Capco",
            company_id=10,
            skills=["Playwright", "Cypress", "Python", "pytest", "API Testing", "Azure DevOps", "CI/CD", "SQL"],
        )

        # Direct score & role checks
        u_role = resolve_user_stream("fullstack", self.screenshot_user["skills"])
        self.assertEqual(compute_role_alignment(u_role, capco_fs), 100)
        self.assertEqual(compute_role_alignment(u_role, php_wp_direct), 0)
        self.assertEqual(compute_role_alignment(u_role, qa_capco), 0)

        m_qa = compute_manual_job_match(self.screenshot_user, qa_capco)
        self.assertEqual(m_qa["role_pct"], 0)
        self.assertLessEqual(m_qa["score"], 25)

        m_php = compute_manual_job_match(self.screenshot_user, php_wp_direct)
        self.assertEqual(m_php["role_pct"], 0)
        self.assertEqual(sorted(m_php["missing_title_tech"]), ["php", "wordpress"])

        # Preview rejects aggregator, PHP/WP missing tech, and QA; keeps Capco Full Stack
        res = _score_onboarding_preview_candidates(
            self.screenshot_user,
            [capco_fs, php_wp_agg, php_wp_direct, qa_capco],
            set(),
            set(),
            now_utc=self.now_utc,
        )
        self.assertEqual([j["id"] for j in res["jobs"]], [101])

    def test_php_and_qa_users_receive_their_own_roles(self):
        php_user = {
            "telegram_id": 9002,
            "role_pref": "backend",
            "experience_level": "1",
            "location_pref": "both",
            "skills": ["PHP", "WordPress", "Laravel", "MySQL", "HTML", "CSS"],
        }
        php_job = self._job(
            jid=201,
            title="PHP Developer (WordPress)",
            company="AgencyDirect",
            skills=["PHP", "WordPress", "HTML", "CSS", "MySQL"],
        )
        m_php = compute_manual_job_match(php_user, php_job)
        self.assertEqual(m_php["role_pct"], 100)
        self.assertEqual(m_php["missing_title_tech"], [])
        self.assertIsNone(should_suppress_push_alert(php_user, php_job, m_php))

        qa_user = {
            "telegram_id": 9003,
            "role_pref": "qa",
            "experience_level": "0",
            "location_pref": "both",
            "skills": ["Playwright", "Cypress", "Python", "pytest", "API Testing", "SQL"],
        }
        qa_job = self._job(
            jid=202,
            title="QA Testing & Automation",
            skills=["Playwright", "Cypress", "Python", "pytest", "API Testing", "CI/CD", "SQL"],
        )
        fs_job = self._job(jid=203, title="Full Stack Engineer", skills=["React", "Node.js"])

        self.assertIn("qa", STREAM_TAXONOMY)
        self.assertEqual(resolve_user_stream("QA Engineer", qa_user["skills"])["stream"], "qa")
        self.assertEqual(compute_role_alignment(resolve_user_stream("qa", qa_user["skills"]), qa_job), 100)
        self.assertEqual(compute_role_alignment(resolve_user_stream("qa", qa_user["skills"]), fs_job), 0)

        # QA job explicitly mentioning user's stream survives
        qa_fs_job = self._job(jid=204, title="QA Engineer (Fullstack)", skills=["Playwright", "React", "Node.js"])
        fs_role = resolve_user_stream("fullstack", ["React", "Node.js"])
        self.assertGreater(compute_role_alignment(fs_role, qa_fs_job), 0)

        # Data ML / DevOps users must NOT match explicit Full Stack Engineer titles
        data_role = resolve_user_stream("data", ["Python", "Machine Learning", "LLMs"])
        self.assertEqual(compute_role_alignment(data_role, fs_job), 0)

    def test_single_stack_markers_and_fullstack_65_guard(self):
        # Single-stack PHP job w/ HTML/CSS must NOT promote to fullstack
        php_streams = classify_job_streams("PHP Developer (WordPress)", skills=["PHP", "WordPress", "HTML", "CSS"])
        self.assertNotIn("fullstack", php_streams)

        # Java Developer (React) overrides marker and promotes to fullstack
        java_react_streams = classify_job_streams("Java Developer (React)", skills=["Java", "Spring Boot", "React"])
        self.assertIn("fullstack", java_react_streams)
        fs_role = resolve_user_stream("fullstack", ["Java", "Spring Boot", "React", "SQL"])
        java_react_job = self._job(jid=301, title="Java Developer (React)", skills=["Java", "Spring Boot", "React"])
        self.assertGreaterEqual(compute_role_alignment(fs_role, java_react_job), 95)

        # Pure Frontend job w/ React+Next.js must NOT promote to fullstack or backend
        fe_streams = classify_job_streams("Staff Software Engineer - Front End", skills=["React", "Next.js", "Vue"])
        self.assertEqual(fe_streams, {"frontend"})

        # Fullstack user w/ backend skills gets 65% on generic Backend Engineer (passes feed/alert, blocked from preview < 70)
        be_job = self._job(jid=302, title="Backend Engineer", skills=["Python", "Django", "PostgreSQL"])
        self.assertEqual(compute_role_alignment(resolve_user_stream("fullstack", ["React", "Python", "Django", "SQL"]), be_job), 65)
        preview_res = _score_onboarding_preview_candidates(
            {"telegram_id": 1, "role_pref": "fullstack", "experience_level": "0", "location_pref": "both", "skills": ["React", "Java", "Spring Boot", "Python", "Django", "SQL"]},
            [be_job, java_react_job],
            set(),
            set(),
            now_utc=self.now_utc,
        )
        self.assertEqual([j["id"] for j in preview_res["jobs"]], [301])

        # Fullstack user w/ ONLY frontend skills + Git must NOT get 65% on Backend Engineer
        fe_only_role = resolve_user_stream("fullstack", ["React", "TypeScript", "CSS", "Git"])
        be_git_job = self._job(jid=303, title="Backend Engineer", skills=["Java", "Spring Boot", "Git"])
        self.assertEqual(compute_role_alignment(fe_only_role, be_git_job), 20)

        # Fullstack user w/ ONLY backend skills + Git must NOT get 65% on Frontend Developer
        be_only_role = resolve_user_stream("fullstack", ["Python", "Django", "SQL", "Git"])
        fe_git_job = self._job(jid=304, title="Frontend Developer", skills=["React", "CSS", "Git"])
        self.assertEqual(compute_role_alignment(be_only_role, fe_git_job), 20)

    def test_dev_allowlist_and_engineering_blocklist(self):
        fs_role = resolve_user_stream("fullstack", ["Python", "React", "SQL"])
        other_role = resolve_user_stream("other", ["Product Strategy"])

        for non_dev in (
            "Korean to Spanish Lyrics Evaluator/Annotator",
            "Senior Product Manager",
            "AI Product Manager",
            "Senior Product Designer",
            "SaaS Co-Founder / CTO",
            "Implementations Operations Specialist",
        ):
            job = self._job(title=non_dev, skills=["Python", "SQL", "React"])
            self.assertEqual(compute_role_alignment(fs_role, job), 0, f"Expected 0 for {non_dev}")

        # Other stream is not blocked by dev allowlist
        pm_job = self._job(title="Senior Product Manager", skills=["Product Strategy"])
        self.assertGreater(compute_role_alignment(other_role, pm_job), 0)

        # Engineering-word blocklist overrides dev allowlist
        for blocked in (
            "Senior Structural Engineer",
            "Sales Engineer",
            "Value Engineer",
            "Application Engr I",
            "Survey Programmer",
            "Production Service Engineer",
            "System Engineer, Endpoint",
        ):
            job = self._job(title=blocked, skills=["Python", "SQL", "AWS"])
            self.assertEqual(compute_role_alignment(fs_role, job), 0, f"Expected blocklist 0 for {blocked}")

    def test_boundaries_and_ignored_contexts(self):
        # .NET vs Network
        self.assertEqual(get_missing_title_tech(["Python"], "Network Engineer"), [])
        self.assertEqual(get_missing_title_tech(["Python"], ".NET Developer"), [".net"])
        self.assertEqual(get_missing_title_tech(["C#"], ".NET Developer"), [])
        self.assertEqual(get_missing_title_tech(["C#"], "ASP.NET Core Developer"), [])

        # Cisco IOS & SAP Labs ignored contexts
        self.assertEqual(get_missing_title_tech(["Python", "Linux"], "Network Engineer (Cisco IOS)"), [])
        self.assertEqual(get_missing_title_tech(["Java", "React"], "Software Engineer - SAP Labs India"), [])
        self.assertEqual(get_missing_title_tech(["Java", "React"], "SAP ABAP Developer"), ["sap"])

        # Golang / Go equivalence & Java vs JavaScript separation
        self.assertEqual(get_missing_title_tech(["Go"], "Golang Backend Developer"), [])
        self.assertEqual(get_missing_title_tech(["JavaScript", "React"], "Java Developer"), ["java"])
        self.assertEqual(get_missing_title_tech(["Spring Boot", "SQL"], "Java Developer"), [])

        # Unknown title tech is safe and non-blocking
        self.assertEqual(get_missing_title_tech(["Python"], "COBOL Mainframe Engineer"), [])

    def test_daily_feed_unchanged_and_follow_override_rules(self):
        be_user = {
            "telegram_id": 9004,
            "role_pref": "backend",
            "experience_level": "1",
            "location_pref": "both",
            "skills": ["Java", "Spring Boot", "SQL", "REST APIs"],
        }
        php_job = self._job(
            jid=401,
            company="TrackedCo",
            company_id=77,
            title="PHP Developer",
            skills=["PHP", "SQL", "REST APIs"],
        )
        m = compute_manual_job_match(be_user, php_job)
        # Daily feed/browse still computes role_pct=100 & score without mutating skill_pct formula
        self.assertEqual(m["role_pct"], 100)
        self.assertEqual(m["missing_title_tech"], ["php"])
        self.assertGreater(m["score"], 0)

        # Push alert blocks unless company is followed
        self.assertIn("missing_title_tech", should_suppress_push_alert(be_user, php_job, m, set()))
        self.assertIsNone(should_suppress_push_alert(be_user, php_job, m, {77}))

        # Onboarding preview has NO follow override and preserves company_id=None direct jobs
        unlinked_fs = self._job(
            jid=402,
            company="UnlinkedDirect",
            company_id=None,
            is_aggregator=False,
            title="Backend Engineer",
            skills=["Java", "Spring Boot", "SQL", "REST APIs"],
        )
        res = _score_onboarding_preview_candidates(
            be_user,
            [php_job, unlinked_fs],
            set(),
            {77},  # even followed!
            now_utc=self.now_utc,
        )
        self.assertEqual([j["id"] for j in res["jobs"]], [402])

    def test_role_rules_startup_validation(self):
        rules = load_role_rules()
        self.assertIn("version", rules)

        with tempfile.TemporaryDirectory() as tmpdir:
            bad_json = Path(tmpdir) / "bad.json"
            bad_json.write_text("{not valid json", encoding="utf-8")
            with self.assertRaises(json.JSONDecodeError):
                load_role_rules(bad_json)

            bad_schema = Path(tmpdir) / "bad_schema.json"
            bad_schema.write_text(json.dumps({"version": "1.0.0"}), encoding="utf-8")
            with self.assertRaises(ValueError):
                load_role_rules(bad_schema)

            empty_allow = Path(tmpdir) / "empty_allow.json"
            broken = dict(rules, dev_title_allowlist=[])
            empty_allow.write_text(json.dumps(broken), encoding="utf-8")
            with self.assertRaises(ValueError):
                load_role_rules(empty_allow)

    def test_golden_set_precision_and_zero_leaks(self):
        fixture_path = Path(__file__).resolve().parent / "fixtures" / "golden_jobs_rfc014.json"
        raw = json.loads(fixture_path.read_text(encoding="utf-8"))
        jobs = [
            dict(j, is_active=True, is_aggregator=bool(j.get("gold_is_aggregator", False)))
            for j in raw["jobs"]
        ]
        profiles = [
            ("fullstack_ss", self.screenshot_user),
            ("fullstack_rn", {"telegram_id": 2, "role_pref": "fullstack", "experience_level": "1", "location_pref": "both", "skills": ["React", "Node.js", "TypeScript", "JavaScript", "PostgreSQL", "Next.js"]}),
            ("frontend", {"telegram_id": 3, "role_pref": "frontend", "experience_level": "0", "location_pref": "both", "skills": ["React", "TypeScript", "JavaScript", "HTML", "CSS", "Next.js"]}),
            ("backend_java", {"telegram_id": 4, "role_pref": "backend", "experience_level": "1", "location_pref": "both", "skills": ["Java", "Spring Boot", "Microservices", "SQL", "Kafka", "Docker", "REST APIs"]}),
            ("backend_php", {"telegram_id": 5, "role_pref": "backend", "experience_level": "1", "location_pref": "both", "skills": ["PHP", "WordPress", "Laravel", "MySQL", "HTML", "CSS"]}),
            ("data_ml", {"telegram_id": 6, "role_pref": "data", "experience_level": "1", "location_pref": "both", "skills": ["Python", "Machine Learning", "PyTorch", "LLMs", "NLP", "RAG", "SQL"]}),
            ("qa", {"telegram_id": 7, "role_pref": "qa", "experience_level": "1", "location_pref": "both", "skills": ["Playwright", "Cypress", "Selenium", "pytest", "API Testing", "Python", "SQL"]}),
        ]

        total_shown = 0
        for pname, u in profiles:
            res = _score_onboarding_preview_candidates(u, jobs, set(), set(), now_utc=self.now_utc)
            for j in res["jobs"]:
                total_shown += 1
                self.assertFalse(j.get("gold_is_aggregator"), f"{pname} got aggregator job {j['id']}")
                self.assertNotEqual(j.get("gold_stream"), "non_dev", f"{pname} got non_dev job {j['id']}: {j['title']}")
                if not pname.startswith("qa"):
                    self.assertNotEqual(j.get("gold_stream"), "qa", f"{pname} got QA job {j['id']}")
        self.assertGreater(total_shown, 0)


if __name__ == "__main__":
    unittest.main()
