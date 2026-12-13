"""
RFC-016 Option B & Release C tests:
- Onboarding preview min_score=45 Gate-3 fresher inclusion + geo/YOE guards
- Pro Sales Page, Onboarding Status, Checkout, and Limit Gates (dynamic pricing & limits)
- Pricing-unavailable fallback & checkout block
- Rollback flag UPGRADE_COPY_V2
- Negative-copy guard (no 500+/530+ below 500, no '1 tap', no removed features, no hardcoded ₹99)
"""
import asyncio
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, MagicMock, patch

from config import settings
from db.manual_jobs import _score_onboarding_preview_candidates
from handlers.payments import checkout_handler, upgrade_command
from utils.keyboards import onboarding_plan_actions_keyboard
from utils.limits import PLAN_LIMITS
from utils.messages import (
    compute_manual_job_match,
    onboarding_plan_status_message,
    upgrade_early_adopter_message,
    upgrade_regular_message,
)


def _make_callback_update(user_id: int = 1524563156, msg_text: str = ""):
    query = MagicMock()
    query.answer = AsyncMock()
    query.edit_message_text = AsyncMock()
    query.message = SimpleNamespace(text=msg_text, reply_markup=None)
    update = SimpleNamespace(
        effective_user=SimpleNamespace(id=user_id, first_name="Harsh"),
        callback_query=query,
        message=None,
    )
    context = SimpleNamespace(
        bot=SimpleNamespace(first_name="Froncy"),
        bot_data={"bot_id": 1},
    )
    return update, context, query


class TestOnboardingPreviewFresherGate(unittest.TestCase):
    def test_admits_zero_yoe_data_user_gate3_match_and_blocks_geo_or_wide_yoe_gap(self):
        now = datetime.now(timezone.utc)
        user = {
            "telegram_id": 1524563156,
            "role_pref": "data",
            "experience_level": "0",
            "skills": ["python", "sql", "machine learning", "pytorch", "fastapi"],
            "location_pref": "all",
            "bot_id": 1,
        }
        pool = [
            # Eligible Gate-3 capped 45% match (min_yoe=2, role>=70, strong skills, India)
            {
                "id": 101,
                "title": "Data Scientist II",
                "company": "Expedia Group",
                "company_id": 11,
                "skills": ["python", "sql", "machine learning"],
                "min_yoe": 2,
                "location": "Bengaluru, India",
                "workplace_type": "Hybrid",
                "salary": "25 LPA",
                "url": "https://example.com/101",
                "source_provider": "GREENHOUSE",
                "source_type": "CAREER_PAGE",
                "is_active": True,
                "posted_at": now - timedelta(hours=4),
                "first_seen_at": now - timedelta(hours=4),
                "posted_at_precision": "datetime",
            },
            # Suppressed: too wide YOE gap (min_yoe=3 for 0-YOE user)
            {
                "id": 102,
                "title": "Staff Data Engineer",
                "company": "BigCo",
                "company_id": 12,
                "skills": ["python", "sql"],
                "min_yoe": 3,
                "location": "Bengaluru, India",
                "workplace_type": "Hybrid",
                "salary": "35 LPA",
                "url": "https://example.com/102",
                "source_provider": "GREENHOUSE",
                "source_type": "CAREER_PAGE",
                "is_active": True,
                "posted_at": now - timedelta(hours=2),
                "first_seen_at": now - timedelta(hours=2),
                "posted_at_precision": "datetime",
            },
            # Suppressed: US-only role for India location_pref='all'
            {
                "id": 103,
                "title": "Data Analyst",
                "company": "US Only Inc",
                "company_id": 13,
                "skills": ["python", "sql"],
                "min_yoe": 0,
                "location": "Austin, TX, United States",
                "workplace_type": "Onsite",
                "salary": "100k USD",
                "url": "https://example.com/103",
                "source_provider": "GREENHOUSE",
                "source_type": "CAREER_PAGE",
                "is_active": True,
                "posted_at": now - timedelta(hours=1),
                "first_seen_at": now - timedelta(hours=1),
                "posted_at_precision": "datetime",
            },
            # Suppressed: unrelated role (< 70 role fit)
            {
                "id": 104,
                "title": "Sales Operations Associate",
                "company": "SalesCorp",
                "company_id": 14,
                "skills": ["crm"],
                "min_yoe": 0,
                "location": "Remote, India",
                "workplace_type": "Remote",
                "salary": "8 LPA",
                "url": "https://example.com/104",
                "source_provider": "GREENHOUSE",
                "source_type": "CAREER_PAGE",
                "is_active": True,
                "posted_at": now - timedelta(hours=1),
                "first_seen_at": now - timedelta(hours=1),
                "posted_at_precision": "datetime",
            },
        ]

        res = _score_onboarding_preview_candidates(
            user, pool, user_mutes=set(), user_follows=set(), now_utc=now
        )
        returned_ids = [j["id"] for j in res["jobs"]]
        self.assertEqual(returned_ids, [101])
        self.assertEqual(res["jobs"][0]["_preview_score"], 45)
        match = compute_manual_job_match(user, res["jobs"][0])
        self.assertGreaterEqual(match["role_pct"], 70)
        self.assertEqual(res["header_mode"], "live")


class TestUpgradeCopyAndDynamicPricing(unittest.TestCase):
    def test_sales_page_and_onboarding_status_dynamic_prices_and_missing_fallback(self):
        with patch.object(settings, "UPGRADE_COPY_V2", True):
            for price in (99, 199):
                early = upgrade_early_adopter_message({"current_price": price}, "Froncy", tracked_count=382)
                reg = upgrade_regular_message({"current_price": price}, "Froncy", tracked_count=382)
                self.assertEqual(early, reg)
                self.assertLessEqual(len(early), 4096)
                self.assertIn(f"₹{price}/month", early)
                self.assertIn("500\\+ company career pages we monitor", early)
                self.assertIn("renews monthly", early.lower())
                self.assertIn("Cancel anytime in Settings", early)
                if price == 199:
                    self.assertNotIn("₹99", early)

                status = onboarding_plan_status_message("free", {"current_price": price}, tracked_count=382)
                self.assertIn(f"₹{price}/month", status)
                self.assertIn("renews monthly", status.lower())
                self.assertIn("Cancel anytime in Settings", status)
                if price == 199:
                    self.assertNotIn("₹99", status)

            no_price_sales = upgrade_early_adopter_message(None, "Froncy", tracked_count=None)
            no_price_status = onboarding_plan_status_message("free", None, tracked_count=None)
            self.assertNotIn("₹", no_price_sales)
            self.assertNotIn("₹", no_price_status)
            self.assertIn("Monthly Pro Pass", no_price_sales)
            self.assertIn("Cancel anytime in Settings", no_price_sales)
            self.assertIn("Cancel anytime in Settings", no_price_status)

    def test_rollback_flag_restores_recoverable_legacy_structure(self):
        with patch.object(settings, "UPGRADE_COPY_V2", False):
            legacy = upgrade_early_adopter_message({"current_price": 199}, "Froncy", tracked_count=382)
            self.assertIn("Stop searching", legacy)
            self.assertIn("₹199/month", legacy)
            self.assertIn("500\\+", legacy)
            self.assertIn("Cancel anytime in Settings", legacy)

            kb = onboarding_plan_actions_keyboard(plan="free", upgrade_price=199, tracked_url=None, tracked_count=382)
            texts = [btn.text for row in kb.inline_keyboard for btn in row]
            self.assertTrue(any("199/mo" in t for t in texts))

    def test_dynamic_limits_change_rendered_copy(self):
        patched_limits = {
            **PLAN_LIMITS,
            "free": {**PLAN_LIMITS["free"], "browse_max": 15, "application_tracking_max": 12, "jobs_per_day": 6},
            "pro": {**PLAN_LIMITS["pro"], "browse_max": 300},
        }
        with (
            patch.object(settings, "UPGRADE_COPY_V2", True),
            patch.dict("utils.limits.PLAN_LIMITS", patched_limits, clear=True),
            patch("db.company_prefs.FREE_FOLLOW_LIMIT", 7),
        ):
            msg = upgrade_early_adopter_message({"current_price": 99}, "Froncy", tracked_count=382)
            self.assertIn("Free: 6", msg)
            self.assertIn("Free: 7 companies", msg)
            self.assertIn("300 Filtered Roles", msg)
            self.assertIn("Free: latest 15", msg)
            self.assertIn("Free: 12 apps", msg)


class TestPaymentsHandlersAndCheckoutBlocking(unittest.IsolatedAsyncioTestCase):
    async def test_upgrade_command_pricing_failure_uses_safe_cta(self):
        update, context, query = _make_callback_update()
        with (
            patch.object(settings, "UPGRADE_COPY_V2", True),
            patch("handlers.payments.get_user", AsyncMock(return_value={"telegram_id": 1, "plan": "free"})),
            patch("handlers.payments.get_pool", return_value=MagicMock()),
            patch("handlers.payments.get_current_pricing", AsyncMock(side_effect=RuntimeError("db down"))),
            patch("db.career_sources.get_tracked_companies_summary", AsyncMock(return_value={"count": 382})),
        ):
            await upgrade_command(update, context)

        query.edit_message_text.assert_awaited_once()
        kwargs = query.edit_message_text.call_args.kwargs
        cta = kwargs["reply_markup"].inline_keyboard[0][0].text
        self.assertEqual(cta, "⚡ Unlock Instant Alerts (Pro)")
        self.assertNotIn("₹", query.edit_message_text.call_args.args[0])

    async def test_checkout_blocked_when_pricing_missing_or_fails(self):
        for bad_pricing in (RuntimeError("db down"), None, {"current_price": None}, {"current_price": 0}):
            update, context, query = _make_callback_update(msg_text="Free Plan Active")
            pricing_mock = (
                AsyncMock(side_effect=bad_pricing)
                if isinstance(bad_pricing, Exception)
                else AsyncMock(return_value=bad_pricing)
            )
            sub_mock = AsyncMock(return_value="https://rzp.io/test")
            with (
                patch.object(settings, "UPGRADE_COPY_V2", True),
                patch("handlers.payments.get_pool", return_value=MagicMock()),
                patch("handlers.payments.get_current_pricing", pricing_mock),
                patch("handlers.payments.create_subscription_link", sub_mock),
            ):
                await checkout_handler(update, context)

            sub_mock.assert_not_awaited()
            rendered = query.edit_message_text.call_args.args[0]
            self.assertIn("Pricing is temporarily unavailable", rendered)
            self.assertNotIn("₹", rendered)

    async def test_checkout_success_displays_monthly_renewal_and_cancel_policy(self):
        update, context, query = _make_callback_update()
        with (
            patch.object(settings, "UPGRADE_COPY_V2", True),
            patch("handlers.payments.get_pool", return_value=MagicMock()),
            patch(
                "handlers.payments.get_current_pricing",
                AsyncMock(return_value={"current_price": 199, "is_early_adopter_active": False}),
            ),
            patch("handlers.payments.create_subscription_link", AsyncMock(return_value="https://rzp.io/sub199")),
        ):
            await checkout_handler(update, context)

        final_call = query.edit_message_text.call_args_list[-1]
        text = final_call.args[0]
        btn = final_call.kwargs["reply_markup"].inline_keyboard[0][0]
        self.assertIn("₹199/month", text)
        self.assertIn("renews monthly", text.lower())
        self.assertIn("activates once payment is confirmed", text)
        self.assertIn("Cancel anytime in Settings", text)
        self.assertNotIn("₹99", text)
        self.assertEqual(btn.text, "💳 Pay ₹199/mo (Tap Here)")


class TestNegativeCopyGuard(unittest.TestCase):
    def test_no_forbidden_claims_or_hardcoded_prices_in_active_funnel(self):
        forbidden = (
            "530+",
            "1 tap",
            "1-tap",
            "easy cancel",
            "cover letter",
            "ats ",
            "ats.",
            "keep using linkedin",
            "before applying",
        )
        with patch.object(settings, "UPGRADE_COPY_V2", True):
            samples = [
                upgrade_early_adopter_message({"current_price": 199}, "Froncy", tracked_count=382),
                upgrade_early_adopter_message(None, "Froncy", tracked_count=382),
                onboarding_plan_status_message("free", {"current_price": 199}, tracked_count=382),
                onboarding_plan_status_message("free", None, tracked_count=382),
            ]
        for text in samples:
            lower = text.lower()
            for bad in forbidden:
                self.assertNotIn(bad, lower, msg=f"Forbidden copy {bad!r} found in: {text}")
            self.assertIn("500\\+", text)
            self.assertNotIn("₹99", text)

        # Verify source files for funnel gates, referral, weekly sample footer & Pro webhook DM
        repo_root = Path(__file__).resolve().parent.parent
        for rel in ("handlers/refer.py", "services/career_sync.py"):
            src = (repo_root / rel).read_text(encoding="utf-8").lower()
            for bad in ("530+", "keep using linkedin"):
                self.assertNotIn(bad, src, msg=f"{bad!r} still present in {rel}")
        self.assertIn("500+", (repo_root / "handlers/refer.py").read_text(encoding="utf-8"))

        main_src = (repo_root / "main.py").read_text(encoding="utf-8")
        webhook_section = main_src.split("You're now on {guru_name} Pro!")[1].split("Type /menu")[0].lower()
        self.assertNotIn("cover letter", webhook_section)
        self.assertNotIn("ats", webhook_section)


if __name__ == "__main__":
    unittest.main()
