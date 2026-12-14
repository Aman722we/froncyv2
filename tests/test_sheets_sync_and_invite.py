"""
Tests for B-009 Shared Brain Sync & Coded Invite Deep-Links:
- services/sheets_sync.py: graceful unconfigured no-op, live_jobs filtering/cap, Bot_Activity append, 24h sync
- handlers/start.py: captures li_<code> on both new and returning onboarded users
"""
import asyncio
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, MagicMock, patch

from config import settings
from handlers.start import start_command
from services.sheets_sync import (
    _parse_service_account_json,
    build_live_jobs_and_stats,
    is_sheets_sync_configured,
    log_bot_activity_to_sheet,
    sync_command_sheet_24h,
)


class _DummyConn:
    def __init__(self, wt_rows=None, job_rows=None):
        self.wt_rows = wt_rows or []
        self.job_rows = job_rows or []
        self.executed = []

    async def execute(self, sql, *args):
        self.executed.append((sql, args))

    async def fetch(self, sql, *args):
        if "GROUP BY 1" in sql:
            return self.wt_rows
        return self.job_rows


class _DummyPool:
    def __init__(self, conn):
        self.conn = conn

    def acquire(self):
        conn = self.conn

        class _Ctx:
            async def __aenter__(self):
                return conn

            async def __aexit__(self, *args):
                return False

        return _Ctx()


class TestBuildLiveJobsAndStats(unittest.TestCase):
    def test_filters_foreign_remote_keeps_salesforce_and_2_to_5_yoe_sde(self):
        now = datetime(2026, 12, 14, 9, 0, tzinfo=timezone.utc)
        rows = [
            # Excluded: foreign remote leak
            {
                "company": "Smartsheet",
                "title": "Software Engineer - Mobile iOS (Remote Eligible in Bulgaria)",
                "min_yoe": 4,
                "workplace_type": "Remote",
                "location": "-REMOTE, BULGARIA-",
                "url": "https://example.com/bg",
                "posted_at": now,
                "first_seen_at": now,
            },
            # Included: active Salesforce <= 6 YOE
            {
                "company": "NeuraFlash",
                "title": "Product Developer, Salesforce",
                "min_yoe": 4,
                "workplace_type": "Remote",
                "location": "Remote - India",
                "url": "https://example.com/nf",
                "posted_at": now - timedelta(days=5),
                "first_seen_at": now - timedelta(days=5),
            },
            # Included: fresh 2-5 YOE Backend
            {
                "company": "Amazon",
                "title": "Software Development Engineer II",
                "min_yoe": 3,
                "workplace_type": "On-site",
                "location": "Bengaluru, India",
                "url": "https://example.com/amz",
                "posted_at": now - timedelta(hours=2),
                "first_seen_at": now - timedelta(hours=2),
            },
        ]
        wt_map = {"Remote": 100, "On-site": 200, "Hybrid": 100}
        values, totals_text, tab_text = build_live_jobs_and_stats(rows, 400, wt_map, now_ist=now)

        titles = [r[1] for r in values[1:]]
        self.assertEqual(len(values) - 1, 2)
        self.assertIn("Product Developer, Salesforce", titles)
        self.assertIn("Software Development Engineer II", titles)
        self.assertFalse(any("Bulgaria" in t for t in titles))
        self.assertIn("400 active jobs total", totals_text)
        self.assertIn("over 100 active Remote roles", totals_text)
        self.assertIn("all 1 active Salesforce", tab_text)


class TestSheetsSyncClient(unittest.IsolatedAsyncioTestCase):
    def test_parses_multiline_and_escaped_railway_service_account_json(self):
        messy = '"{\n  \\"type\\": \\"service_account\\",\n  \\"private_key\\": \\"-----BEGIN PRIVATE KEY-----\n\\\\nABC\\\\nDEF\n-----END PRIVATE KEY-----\\\\n\\"\n}"'
        parsed = _parse_service_account_json(messy)
        self.assertEqual(parsed["type"], "service_account")
        self.assertEqual(parsed["private_key"], "-----BEGIN PRIVATE KEY-----\nABC\nDEF\n-----END PRIVATE KEY-----\n")

    async def test_unconfigured_returns_false_cleanly(self):
        with (
            patch.object(settings, "GOOGLE_SERVICE_ACCOUNT_JSON", ""),
            patch.object(settings, "COMMAND_SHEET_ID", ""),
        ):
            self.assertFalse(is_sheets_sync_configured())
            ok1 = await log_bot_activity_to_sheet(event="started", telegram_id=123)
            ok2 = await sync_command_sheet_24h()
            self.assertFalse(ok1)
            self.assertFalse(ok2)

    async def test_log_bot_activity_appends_exact_columns(self):
        mock_resp = MagicMock(status_code=200, text="ok")
        mock_client = MagicMock()
        mock_client.post = AsyncMock(return_value=mock_resp)
        mock_client.__aenter__ = AsyncMock(return_value=mock_client)
        mock_client.__aexit__ = AsyncMock(return_value=False)

        with (
            patch.object(settings, "GOOGLE_SERVICE_ACCOUNT_JSON", '{"client_email":"sa@test"}'),
            patch.object(settings, "COMMAND_SHEET_ID", "sheet123"),
            patch("services.sheets_sync._get_access_token", AsyncMock(return_value="tok123")),
            patch("services.sheets_sync.httpx.AsyncClient", return_value=mock_client),
        ):
            ok = await log_bot_activity_to_sheet(
                event="onboarded",
                telegram_id=999,
                first_name="Rohit",
                username=None,
                invite_code="li_k8m2",
                stream="backend",
                yoe="3",
                plan="free",
                details="skills=5",
            )
        self.assertTrue(ok)
        mock_client.post.assert_awaited_once()
        payload = mock_client.post.call_args.kwargs["json"]["values"][0]
        self.assertEqual(payload[1:], ["onboarded", "li_k8m2", "Rohit", "(no username)", "999", "backend", "3", "free", "skills=5"])

    async def test_sync_24h_updates_live_jobs_and_founder_memory(self):
        now = datetime(2026, 12, 14, 9, 0, tzinfo=timezone.utc)
        conn = _DummyConn(
            wt_rows=[{"wt": "Remote", "cnt": 10}, {"wt": "On-site", "cnt": 20}],
            job_rows=[
                {
                    "company": "Razorpay",
                    "title": "Backend Engineer",
                    "min_yoe": 3,
                    "workplace_type": "On-site",
                    "location": "Bengaluru, India",
                    "url": "https://example.com/rzp",
                    "posted_at": now,
                    "first_seen_at": now,
                }
            ],
        )
        mock_client = MagicMock()
        mock_client.post = AsyncMock(return_value=MagicMock(status_code=200, text="ok"))
        mock_client.put = AsyncMock(return_value=MagicMock(status_code=200, text="ok"))
        mock_client.get = AsyncMock(
            return_value=MagicMock(
                status_code=200,
                json=lambda: {"values": [["Category", "Fact"], ["Live DB Totals", "old"], ["Live_Jobs Tab", "old"]]},
            )
        )
        mock_client.__aenter__ = AsyncMock(return_value=mock_client)
        mock_client.__aexit__ = AsyncMock(return_value=False)

        with (
            patch.object(settings, "GOOGLE_SERVICE_ACCOUNT_JSON", '{"client_email":"sa@test"}'),
            patch.object(settings, "COMMAND_SHEET_ID", "sheet123"),
            patch("db.connection.get_pool", return_value=_DummyPool(conn)),
            patch("services.sheets_sync._get_access_token", AsyncMock(return_value="tok123")),
            patch("services.sheets_sync.httpx.AsyncClient", return_value=mock_client),
        ):
            ok = await sync_command_sheet_24h()

        self.assertTrue(ok)
        # Clear + write Live_Jobs + 2 Founder_Memory cell updates
        mock_client.post.assert_awaited_once()
        self.assertEqual(mock_client.put.await_count, 3)


class TestCodedInviteStartCapture(unittest.IsolatedAsyncioTestCase):
    async def test_returning_user_clicking_coded_invite_persists_and_logs(self):
        conn = _DummyConn()
        placeholder = MagicMock()
        placeholder.delete = AsyncMock()
        msg = MagicMock()
        msg.reply_text = AsyncMock(side_effect=[placeholder, MagicMock()])

        update = SimpleNamespace(
            effective_user=SimpleNamespace(id=555, username=None, first_name="DarkKnight"),
            message=msg,
        )
        context = SimpleNamespace(
            args=["li_k8m2"],
            user_data={},
            bot_data={"bot_id": 1},
            bot=SimpleNamespace(first_name="Froncy"),
        )
        db_user = {
            "telegram_id": 555,
            "first_name": "DarkKnight",
            "plan": "free",
            "is_onboarded": True,
            "skills_need_review": False,
        }
        sheet_mock = AsyncMock(return_value=True)

        with (
            patch("handlers.start.get_user", AsyncMock(return_value=db_user)),
            patch("handlers.start.get_or_create_user", AsyncMock(return_value=db_user)),
            patch("handlers.start.get_pool", return_value=_DummyPool(conn)),
            patch("services.pricing_service.get_current_pricing", AsyncMock(return_value={"current_price": 99})),
            patch("services.sheets_sync.log_bot_activity_to_sheet", sheet_mock),
        ):
            await start_command(update, context)
            await asyncio.sleep(0)

        self.assertEqual(context.user_data.get("invite_code"), "li_k8m2")
        self.assertTrue(any("invite_code" in sql and args[0] == "li_k8m2" for sql, args in conn.executed))
        sheet_mock.assert_awaited_once()
        self.assertEqual(sheet_mock.call_args.kwargs["invite_code"], "li_k8m2")
        self.assertEqual(sheet_mock.call_args.kwargs["event"], "started")


if __name__ == "__main__":
    unittest.main()
