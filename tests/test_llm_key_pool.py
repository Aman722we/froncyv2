"""
Unit tests for LLM API key pool rotation, 429 cooldowns, and dead/restricted key blacklisting.
"""
import json
import os
import sys
import unittest
from types import SimpleNamespace
from unittest.mock import patch

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

import services.llm_service as llm_service


class _FakeRestrictedError(Exception):
    def __init__(self, msg="Error code: 400 - Organization has been restricted.", status_code=400):
        super().__init__(msg)
        self.status_code = status_code


class TestLLMKeyPool(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        llm_service._key_cooldowns.clear()
        llm_service._dead_keys.clear()
        llm_service._rr_index_8b = 0
        llm_service._rr_index_70b = 0

    async def test_restricted_key_blacklisted_and_healthy_key_succeeds(self):
        used_keys = []
        valid_payload = json.dumps(
            {
                "skills": ["Python", "PostgreSQL"],
                "min_yoe": 2,
                "max_yoe": 4,
                "salary": "Not disclosed",
                "workplace_type": "Hybrid",
                "role_category": "Backend & API Development",
                "role_summary": "Backend service engineering in Python.",
                "is_fresher_friendly": True,
            }
        )

        class _FakeCompletions:
            def __init__(self, api_key):
                self._api_key = api_key

            async def create(self, **kwargs):
                used_keys.append(self._api_key)
                if self._api_key == "bad_key_123456":
                    raise _FakeRestrictedError()
                return SimpleNamespace(
                    choices=[SimpleNamespace(message=SimpleNamespace(content=valid_payload))]
                )

        def _fake_openai(base_url=None, api_key=None, timeout=None, max_retries=0):
            return SimpleNamespace(chat=SimpleNamespace(completions=_FakeCompletions(api_key)))

        with patch.object(llm_service.settings, "NVIDIA_API_KEY_8B", "bad_key_123456,good_key_abcdef"), \
             patch("services.llm_service.AsyncOpenAI", side_effect=_fake_openai):
            res1 = await llm_service.extract_job_metadata("Python and PostgreSQL backend", "Backend Engineer", "Bengaluru")
            res2 = await llm_service.extract_job_metadata("Python and PostgreSQL backend", "Backend Engineer", "Bengaluru")

        self.assertEqual(res1["min_yoe"], 2)
        self.assertEqual(res2["role_summary"], "Backend service engineering in Python.")
        # First job tried bad key once then good key; second job skipped bad key completely
        self.assertEqual(used_keys, ["bad_key_123456", "good_key_abcdef", "good_key_abcdef"])
        self.assertIn("bad_key_123456", llm_service._dead_keys)

    async def test_all_keys_restricted_exits_cleanly_with_fallback(self):
        class _FakeCompletions:
            async def create(self, **kwargs):
                raise _FakeRestrictedError()

        def _fake_openai(base_url=None, api_key=None, timeout=None, max_retries=0):
            return SimpleNamespace(chat=SimpleNamespace(completions=_FakeCompletions()))

        with patch.object(llm_service.settings, "NVIDIA_API_KEY_8B", "dead1_111111,dead2_222222"), \
             patch.object(llm_service, "_maybe_notify_admin_llm_failure", return_value=None), \
             patch("services.llm_service.AsyncOpenAI", side_effect=_fake_openai):
            res = await llm_service.extract_job_metadata("Python FastAPI developer", "Backend Engineer", "India")

        self.assertIn("Python", res["skills"])
        self.assertEqual(res["role_summary"], "")
        self.assertEqual(llm_service._dead_keys, {"dead1_111111", "dead2_222222"})


if __name__ == "__main__":
    unittest.main()
