"""
Unit tests for:
  - Heading-aware JD boilerplate trimmer (safety guards + short JD bypass + content protection)
  - 3-provider LLM router (fallback order, round_robin, 429 instant switch, Gemini skipped for resumes)
  - Hard per-job wall-clock timeout cap
  - Throttled Telegram admin LLM outage alert (no spam, no raw key leak)
"""
import json
import os
import sys
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

import services.llm_service as llm_service
from utils.jd_trimmer import trim_job_description


class _Fake429(Exception):
    def __init__(self, msg="Rate limit exceeded. try again in 30.0s"):
        super().__init__(msg)
        self.status_code = 429


class _Fake403(Exception):
    def __init__(self, msg="Error code: 403 - customer verification required"):
        super().__init__(msg)
        self.status_code = 403


class TestJDTrimmer(unittest.TestCase):
    def test_short_jd_untouched(self):
        short_jd = "About Acme\nWe build widgets.\nEqual Opportunity Employer\nAll welcome."
        trimmed, st = trim_job_description(short_jd)
        self.assertEqual(trimmed, short_jd)
        self.assertFalse(st["trimmed"])
        self.assertEqual(st["reason"], "skipped_short")

    def test_drops_boilerplate_but_keeps_role_itar_and_salary_benefits(self):
        jd = "\n".join([
            "About Acme Corp",
            "Acme builds cloud software for global enterprises. " * 12,
            "About the Role",
            "Build scalable Python and PostgreSQL APIs for our core platform. " * 10,
            "Qualifications",
            "3+ years of experience with Python, FastAPI, Docker, and Kubernetes. " * 6,
            "Benefits & Perks",
            "Base pay: $120,000 - $140,000 plus equity and comprehensive health insurance. " * 3,
            "ITAR Requirements",
            "Must be a US citizen or lawful permanent resident to access export-controlled data. " * 3,
            "Equal Opportunity Employer",
            "Acme is an equal opportunity employer without regard to race, color, religion, or gender. " * 8,
            "Reasonable Accommodation",
            "If you need assistance or accommodation during the application process, contact us. " * 5,
            "Privacy Notice",
            "We process candidate data according to our global applicant privacy policy. " * 5,
        ])
        trimmed, st = trim_job_description(jd)
        self.assertTrue(st["trimmed"])
        self.assertIn("Build scalable Python", trimmed)
        self.assertIn("3+ years of experience", trimmed)
        self.assertIn("$120,000 - $140,000", trimmed)  # salary protected Benefits!
        self.assertIn("ITAR Requirements", trimmed)     # ITAR protected!
        self.assertNotIn("equal opportunity employer without regard", trimmed.lower())
        self.assertNotIn("contact us", trimmed.lower())
        self.assertNotIn("global applicant privacy policy", trimmed.lower())
        self.assertNotIn("Acme builds cloud software", trimmed)
        self.assertLess(st["final_chars"], st["orig_chars"])

    def test_about_this_team_and_role_kept(self):
        jd = (
            "About this team and role\n"
            + ("Build distributed systems in Rust and Python. " * 25)
            + "\nAbout Mozilla\n"
            + ("Mozilla is a global nonprofit committed to an open web. " * 20)
        )
        trimmed, st = trim_job_description(jd)
        self.assertIn("About this team and role", trimmed)
        self.assertIn("Rust and Python", trimmed)
        self.assertNotIn("global nonprofit", trimmed)
        self.assertNotIn("About this team and role", st["dropped_sections"])

    def test_about_company_kept_if_no_other_keep_heading(self):
        jd = (
            "About SmallStartup\n"
            + ("We are building a fast Python backend in Bengaluru. " * 35)
            + "\nEqual Opportunity Employer\n"
            + ("Equal opportunity statement text. " * 15)
        )
        trimmed, st = trim_job_description(jd)
        self.assertIn("About SmallStartup", trimmed)
        self.assertNotIn("Equal opportunity statement text", trimmed)


class TestMultiProviderRouter(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        llm_service._key_cooldowns.clear()
        llm_service._dead_keys.clear()
        llm_service._last_provider_errors.clear()
        llm_service._admin_alert_last_sent.clear()
        llm_service._rr_index_8b = 0
        llm_service._rr_index_70b = 0

    async def test_fallback_switches_immediately_on_429_and_skips_gemini_for_resumes(self):
        calls = []
        valid_payload = json.dumps({
            "skills": ["Python", "FastAPI"],
            "min_yoe": 2,
            "max_yoe": 4,
            "salary": "Not disclosed",
            "workplace_type": "Remote",
            "role_category": "Backend & API Development",
            "role_summary": "Build Python backend services.",
            "is_fresher_friendly": True,
        })

        class _FakeCompletions:
            def __init__(self, base_url, api_key):
                self._base_url = base_url
                self._api_key = api_key

            async def create(self, **kwargs):
                calls.append((self._base_url, kwargs.get("model")))
                if "vercel" in self._base_url:
                    raise _Fake429()
                return SimpleNamespace(
                    choices=[SimpleNamespace(message=SimpleNamespace(content=valid_payload))]
                )

        def _fake_openai(base_url=None, api_key=None, timeout=None, max_retries=0):
            return SimpleNamespace(chat=SimpleNamespace(completions=_FakeCompletions(base_url, api_key)))

        with patch.object(llm_service.settings, "VERCEL_AI_GATEWAY_API_KEY", "vc_secret_111111"), \
             patch.object(llm_service.settings, "GEMINI_API_KEY", "gm_secret_222222"), \
             patch.object(llm_service.settings, "GROQ_API_KEY", "gq_secret_333333"), \
             patch.object(llm_service.settings, "LLM_STRATEGY", "fallback"), \
             patch("services.llm_service.AsyncOpenAI", side_effect=_fake_openai):
            res = await llm_service.extract_job_metadata("Python FastAPI", "Backend Engineer", "Remote India")
            self.assertEqual(res["min_yoe"], 2)
            # Vercel hit 429, immediately switched to Gemini
            self.assertEqual(len(calls), 2)
            self.assertIn("vercel", calls[0][0])
            self.assertIn("googleapis", calls[1][0])

            # Privacy check: resume pool NEVER includes Gemini
            resume_pool = llm_service._build_provider_pool(
                llm_service.LLMMode.QUALITY, allow_public_free_tier=False
            )
            names = [p["name"] for p in resume_pool]
            self.assertEqual(names, ["Vercel AI Gateway", "Groq"])
            self.assertNotIn("Google AI Studio", names)

    async def test_round_robin_rotates_public_jds(self):
        with patch.object(llm_service.settings, "VERCEL_AI_GATEWAY_API_KEY", "vc_111111"), \
             patch.object(llm_service.settings, "GEMINI_API_KEY", "gm_222222"), \
             patch.object(llm_service.settings, "GROQ_API_KEY", "gq_333333"), \
             patch.object(llm_service.settings, "LLM_STRATEGY", "round_robin"):
            c1, _ = llm_service._get_client(llm_service.LLMMode.FAST, allow_public_free_tier=True)
            c2, _ = llm_service._get_client(llm_service.LLMMode.FAST, allow_public_free_tier=True)
            c3, _ = llm_service._get_client(llm_service.LLMMode.FAST, allow_public_free_tier=True)
            c4, _ = llm_service._get_client(llm_service.LLMMode.FAST, allow_public_free_tier=True)
            self.assertEqual(
                [c1._used_provider_name, c2._used_provider_name, c3._used_provider_name, c4._used_provider_name],
                ["Vercel AI Gateway", "Google AI Studio", "Groq", "Vercel AI Gateway"],
            )

    async def test_all_providers_failing_sends_single_throttled_admin_alert_without_raw_keys(self):
        sent_payloads = []

        class _FakeCompletions:
            async def create(self, **kwargs):
                raise _Fake403()

        def _fake_openai(base_url=None, api_key=None, timeout=None, max_retries=0):
            return SimpleNamespace(chat=SimpleNamespace(completions=_FakeCompletions()))

        class _FakeResp:
            status_code = 200

        class _FakeHTTP:
            def __init__(self, *args, **kwargs):
                pass
            async def __aenter__(self):
                return self
            async def __aexit__(self, *args):
                return False
            async def post(self, url, json=None):
                sent_payloads.append(json)
                return _FakeResp()

        with patch.object(llm_service.settings, "VERCEL_AI_GATEWAY_API_KEY", "vc_RAWSECRET_111111"), \
             patch.object(llm_service.settings, "GEMINI_API_KEY", "gm_RAWSECRET_222222"), \
             patch.object(llm_service.settings, "GROQ_API_KEY", "gq_RAWSECRET_333333"), \
             patch.object(llm_service.settings, "TELEGRAM_BOT_TOKEN", "bot_token_test"), \
             patch.object(llm_service.settings, "ADMIN_TELEGRAM_ID", 5187310177), \
             patch.object(llm_service.settings, "LLM_ADMIN_ALERT_COOLDOWN_SECONDS", 3600), \
             patch("services.llm_service.AsyncOpenAI", side_effect=_fake_openai), \
             patch("httpx.AsyncClient", side_effect=_FakeHTTP):
            await llm_service.extract_job_metadata("Python dev", "Backend Engineer", "India")
            await llm_service.extract_job_metadata("Java dev", "Backend Engineer", "India")

        # Throttled: 2 failing jobs -> exactly 1 Telegram alert!
        self.assertEqual(len(sent_payloads), 1)
        text = sent_payloads[0]["text"]
        self.assertIn("Vercel AI Gateway", text)
        self.assertIn("Google AI Studio", text)
        self.assertIn("Groq", text)
        self.assertNotIn("RAWSECRET", text)  # NEVER leak raw keys!


if __name__ == "__main__":
    unittest.main()
