"""
Unit tests for SmartRecruiters career fetcher, geo classifier, and token verification.
"""
import os
import sys
import unittest
from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock, MagicMock, patch

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from services.career_fetcher import fetch_jobs_for_source, fetch_smartrecruiters_jobs, verify_board_token
from utils.geo_classifier import extract_locations_from_raw_job, tally_raw_jobs
from utils.helpers import DATETIME_PROVIDERS


class TestSmartRecruitersFetcher(unittest.IsolatedAsyncioTestCase):
    def test_datetime_provider_registered(self):
        self.assertIn("SMARTRECRUITERS", DATETIME_PROVIDERS)

    def test_geo_classifier_smartrecruiters(self):
        raw_jobs = [
            {
                "id": "1",
                "name": "Software Engineer - Backend",
                "location": {"city": "Bengaluru", "region": "Karnataka", "country": "in", "fullLocation": "Bengaluru, Karnataka, India"},
                "department": {"label": "Engineering"},
            },
            {
                "id": "2",
                "name": "Territory Sales Manager",
                "location": {"fullLocation": "Mumbai, Maharashtra, India"},
                "function": {"label": "Sales"},
            },
        ]
        self.assertEqual(extract_locations_from_raw_job(raw_jobs[0], "SMARTRECRUITERS"), ["Bengaluru, Karnataka, India"])
        tally = tally_raw_jobs(raw_jobs, "SMARTRECRUITERS")
        self.assertEqual(tally["total_board_jobs"], 2)
        self.assertEqual(tally["india_tech_jobs"], 1)
        self.assertEqual(tally["india_non_tech_jobs"], 1)

    async def test_fetch_smartrecruiters_fetches_details_only_for_fresh_tech(self):
        fresh_iso = (datetime.now(timezone.utc) - timedelta(hours=3)).isoformat().replace("+00:00", "Z")
        stale_iso = (datetime.now(timezone.utc) - timedelta(days=90)).isoformat().replace("+00:00", "Z")

        list_payload = {
            "totalFound": 3,
            "content": [
                {
                    "id": "101",
                    "name": "Software Engineer I",
                    "company": {"identifier": "Swiggy"},
                    "releasedDate": fresh_iso,
                    "location": {"fullLocation": "Bengaluru, KA, India"},
                    "department": {"label": "Engineering"},
                },
                {
                    "id": "102",
                    "name": "Sales Executive",
                    "company": {"identifier": "Swiggy"},
                    "releasedDate": fresh_iso,
                    "location": {"fullLocation": "Mumbai, MH, India"},
                    "function": {"label": "Sales"},
                },
                {
                    "id": "103",
                    "name": "Backend Developer",
                    "company": {"identifier": "Swiggy"},
                    "releasedDate": stale_iso,
                    "location": {"fullLocation": "Hyderabad, TS, India"},
                    "department": {"label": "Engineering"},
                },
            ],
        }
        detail_payload = {
            "id": "101",
            "postingUrl": "https://jobs.smartrecruiters.com/Swiggy/101-software-engineer-i",
            "jobAd": {
                "sections": {
                    "jobDescription": {"text": "<p>Build distributed systems in Python and Go.</p>"},
                    "qualifications": {"text": "<ul><li>0-1 years experience</li></ul>"},
                }
            },
        }

        called_urls = []

        class _FakeResp:
            def __init__(self, status_code, payload):
                self.status_code = status_code
                self._payload = payload

            def raise_for_status(self):
                if self.status_code >= 400:
                    raise RuntimeError(f"HTTP {self.status_code}")

            def json(self):
                return self._payload

        class _FakeClient:
            def __init__(self, *args, **kwargs):
                pass

            async def __aenter__(self):
                return self

            async def __aexit__(self, exc_type, exc, tb):
                return False

            async def get(self, url, params=None, headers=None):
                called_urls.append((url, params))
                if url.endswith("/postings"):
                    return _FakeResp(200, list_payload)
                if url.endswith("/postings/101"):
                    return _FakeResp(200, detail_payload)
                return _FakeResp(404, {})

        with patch("services.career_fetcher.httpx.AsyncClient", _FakeClient):
            jobs, raw, trunc = await fetch_jobs_for_source({"provider": "SMARTRECRUITERS", "board_token": "Swiggy"})

        self.assertFalse(trunc)
        self.assertEqual(len(raw), 3)
        self.assertEqual(len(jobs), 3)

        # Only job 101 (fresh + tech) should trigger detail API fetch; list call should include country=in
        self.assertEqual(called_urls[0][1]["country"], "in")
        detail_calls = [u for u, _ in called_urls if "/postings/" in u]
        self.assertEqual(len(detail_calls), 1)
        self.assertTrue(detail_calls[0].endswith("/101"))

        by_id = {j["external_id"]: j for j in jobs}
        self.assertEqual(by_id["101"]["job_url"], "https://jobs.smartrecruiters.com/Swiggy/101-software-engineer-i")
        self.assertIn("Build distributed systems in Python and Go.", by_id["101"]["description"])
        self.assertEqual(by_id["101"]["source_provider"], "SMARTRECRUITERS")
        self.assertEqual(by_id["103"]["description"], "")

    async def test_verify_board_token_smartrecruiters(self):
        class _OkResp:
            status_code = 200

        class _Client:
            def __init__(self, *args, **kwargs):
                pass

            async def __aenter__(self):
                return self

            async def __aexit__(self, exc_type, exc, tb):
                return False

            async def get(self, url, **kwargs):
                self.last_url = url
                return _OkResp()

        with patch("services.career_fetcher.httpx.AsyncClient", _Client):
            self.assertTrue(await verify_board_token("SMARTRECRUITERS", "PhonePeLimited"))
            self.assertFalse(await verify_board_token("SMARTRECRUITERS", ""))


if __name__ == "__main__":
    unittest.main()
