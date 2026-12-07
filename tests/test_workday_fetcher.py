"""
Unit tests for Workday fetcher (cookie warmup, India searchText fallback, 429 retry, pre-detail gating, batching).
"""
import os
import sys
import unittest
from unittest.mock import AsyncMock, patch

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from services.career_fetcher import fetch_jobs_for_source, verify_board_token


class _FakeWDResp:
    def __init__(self, status_code, payload=None, headers=None):
        self.status_code = status_code
        self._payload = payload or {}
        self.headers = headers or {}

    def json(self):
        return self._payload


class TestWorkdayFetcher(unittest.IsolatedAsyncioTestCase):
    async def test_workday_warmup_india_search_and_pre_detail_gating(self):
        calls = []

        class _FakeSession:
            async def __aenter__(self):
                return self

            async def __aexit__(self, exc_type, exc, tb):
                return False

            async def get(self, url, **kwargs):
                calls.append(("GET", url))
                if url.endswith("/en-US/NVIDIAExternalCareerSite"):
                    return _FakeWDResp(200)
                if url.endswith("/job/Bengaluru/SWE-I_JR1"):
                    return _FakeWDResp(
                        200,
                        {
                            "jobPostingInfo": {
                                "jobDescription": "<p>Python and React engineer in Bengaluru.</p>",
                                "location": "India, Bengaluru",
                            }
                        },
                    )
                return _FakeWDResp(404)

            async def post(self, url, json=None, **kwargs):
                calls.append(("POST", url, json))
                st = (json or {}).get("searchText", "")
                if st == "":
                    return _FakeWDResp(200, {"total": 2000, "jobPostings": [{"title": "US Only Job", "externalPath": "/job/US/X", "locationsText": "Santa Clara, CA"}]})
                return _FakeWDResp(
                    200,
                    {
                        "total": 3,
                        "jobPostings": [
                            {"title": "Software Engineer I", "externalPath": "/job/Bengaluru/SWE-I_JR1", "locationsText": "India, Bengaluru", "postedOn": "Posted Today", "bulletFields": ["JR1"]},
                            {"title": "Account Executive", "externalPath": "/job/Bengaluru/Sales_JR2", "locationsText": "India, Bengaluru", "postedOn": "Posted Today", "bulletFields": ["JR2"]},
                            {"title": "Backend Engineer", "externalPath": "/job/Bengaluru/Old_JR3", "locationsText": "India, Bengaluru", "postedOn": "Posted 30+ Days Ago", "bulletFields": ["JR3"]},
                        ],
                    },
                )

        with patch("services.career_fetcher._make_workday_session", AsyncMock(return_value=_FakeSession())), \
             patch("db.career_sources.job_already_exists", AsyncMock(return_value=False)):
            jobs, raw, trunc = await fetch_jobs_for_source(
                {"provider": "WORKDAY", "board_token": "nvidia.wd5.myworkdayjobs.com/NVIDIAExternalCareerSite"}
            )

        self.assertFalse(trunc)
        self.assertEqual(len(jobs), 3)
        # Warmup GET + 2 POSTs (global + India) + ONLY 1 detail GET (skipped non-tech JR2 and stale JR3)
        get_urls = [c[1] for c in calls if c[0] == "GET"]
        self.assertEqual(len(get_urls), 2)
        self.assertTrue(get_urls[0].endswith("/en-US/NVIDIAExternalCareerSite"))
        self.assertTrue(get_urls[1].endswith("/job/Bengaluru/SWE-I_JR1"))
        by_id = {j["external_id"]: j for j in jobs}
        self.assertIn("Python and React engineer", by_id["JR1"]["description"])
        self.assertEqual(by_id["JR2"]["description"], "")
        self.assertEqual(by_id["JR3"]["description"], "")

    async def test_workday_429_retries_and_verify_token(self):
        attempts = {"post": 0}

        class _RetrySession:
            async def __aenter__(self):
                return self

            async def __aexit__(self, exc_type, exc, tb):
                return False

            async def get(self, url, **kwargs):
                return _FakeWDResp(200)

            async def post(self, url, **kwargs):
                attempts["post"] += 1
                if attempts["post"] == 1:
                    return _FakeWDResp(429, headers={"Retry-After": "0"})
                return _FakeWDResp(200, {"total": 1, "jobPostings": []})

        with patch("services.career_fetcher._make_workday_session", AsyncMock(return_value=_RetrySession())):
            ok = await verify_board_token("WORKDAY", "nvidia.wd5.myworkdayjobs.com/NVIDIAExternalCareerSite")
        self.assertTrue(ok)
        self.assertEqual(attempts["post"], 2)

    async def test_workday_detail_cap_defers_excess_unsaved_jobs(self):
        detail_calls = []

        class _CapSession:
            async def __aenter__(self):
                return self

            async def __aexit__(self, exc_type, exc, tb):
                return False

            async def get(self, url, **kwargs):
                if "/wday/cxs/" in url:
                    detail_calls.append(url)
                    return _FakeWDResp(200, {"jobPostingInfo": {"jobDescription": "<p>Python SWE</p>", "location": "Bengaluru, India"}})
                return _FakeWDResp(200)

            async def post(self, url, json=None, **kwargs):
                return _FakeWDResp(
                    200,
                    {
                        "total": 4,
                        "jobPostings": [
                            {"title": "Software Engineer 1", "externalPath": "/job/BLR/SWE_R1", "locationsText": "India", "postedOn": "Posted Today", "bulletFields": ["R1"]},
                            {"title": "Software Engineer 2", "externalPath": "/job/BLR/SWE_R2", "locationsText": "India", "postedOn": "Posted Today", "bulletFields": ["R2"]},
                            {"title": "Software Engineer 3", "externalPath": "/job/BLR/SWE_R3", "locationsText": "India", "postedOn": "Posted Today", "bulletFields": ["R3"]},
                            {"title": "Already Saved SWE", "externalPath": "/job/BLR/SWE_OLD", "locationsText": "India", "postedOn": "Posted Today", "bulletFields": ["OLD1"]},
                        ],
                    },
                )

        async def _fake_exists(provider, ext_id):
            return ext_id == "OLD1"

        from config import settings
        with patch("services.career_fetcher._make_workday_session", AsyncMock(return_value=_CapSession())), \
             patch("db.career_sources.job_already_exists", side_effect=_fake_exists), \
             patch.object(settings, "WORKDAY_MAX_DETAILS_PER_RUN", 2), \
             patch("asyncio.sleep", AsyncMock()):
            jobs, _, _ = await fetch_jobs_for_source(
                {"provider": "WORKDAY", "board_token": "acme.wd1.myworkdayjobs.com/Careers"}
            )

        # Capped at 2 new detail fetches; R3 deferred to next run; OLD1 kept for expiration tracking
        self.assertEqual(len(detail_calls), 2)
        returned_ids = [j["external_id"] for j in jobs]
        self.assertEqual(returned_ids, ["R1", "R2", "OLD1"])

    async def test_workday_429_circuit_breaker_stops_batch(self):
        from services.career_sync import run_career_sync

        sources = [
            {"id": 1, "company_name": "GHCo", "provider": "GREENHOUSE", "board_token": "ghco"},
            {"id": 2, "company_name": "WD1", "provider": "WORKDAY", "board_token": "wd1.wd5.myworkdayjobs.com/Site"},
            {"id": 3, "company_name": "WD2", "provider": "WORKDAY", "board_token": "wd2.wd5.myworkdayjobs.com/Site"},
            {"id": 4, "company_name": "WD3", "provider": "WORKDAY", "board_token": "wd3.wd5.myworkdayjobs.com/Site"},
        ]
        called_companies = []

        async def _fake_sync_one(source):
            called_companies.append(source["company_name"])
            if source["company_name"] == "WD1":
                return {
                    "company": "WD1", "fetched": 0, "new": 0, "duplicates": 0,
                    "stale_dropped": 0, "non_tech_dropped": 0, "errors": 1,
                    "deactivated": 0, "last_error": "Workday HTTP 429 on warmup", "rate_limited": True,
                }
            return {
                "company": source["company_name"], "fetched": 5, "new": 0, "duplicates": 5,
                "stale_dropped": 0, "non_tech_dropped": 0, "errors": 0,
                "deactivated": 0, "last_error": None, "rate_limited": False,
            }

        with patch("services.career_sync.get_active_career_sources", AsyncMock(return_value=sources)), \
             patch("services.career_sync.sync_one_source", side_effect=_fake_sync_one), \
             patch("asyncio.sleep", AsyncMock()):
            summaries = await run_career_sync()

        self.assertEqual(called_companies, ["GHCo", "WD1"])
        self.assertEqual(len(summaries), 2)
        self.assertTrue(summaries[1]["rate_limited"])


if __name__ == "__main__":
    unittest.main()
