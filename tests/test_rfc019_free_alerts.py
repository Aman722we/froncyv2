"""RFC-019 test suite: First 5 Instant Alerts Free (B-008)."""
import asyncio
import sys
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from telegram.error import BadRequest, Forbidden, TimedOut

from services.free_alert_service import (
    build_free_alert_copy,
    build_teaser_copy,
    claim_free_alert_slot,
    claim_teaser_slot,
    format_free_preview_status,
    has_recent_free_alert,
    is_silent_night_ist,
    is_user_eligible_for_free_preview,
    parse_int_id_set,
    rollback_free_alert_slot,
    rollback_teaser_slot,
)
from utils.job_filter import DECISION_ALLOW, is_allowed_on_surface
from utils.messages import compute_manual_job_match
from utils.safe_send import safe_send_message_with_outcome


class _FakeConn:
    """In-memory asyncpg-like connection for testing atomic claim/rollback/multi-tenant counters."""

    def __init__(self):
        self.users = {}  # (uid, bot_id) -> {"used": int, "teaser": bool}
        self.alerts = []  # list of dicts {id, telegram_id, bot_id, job_id, sent_at}
        self._next_id = 1
        self._lock = asyncio.Lock()

    @asynccontextmanager
    async def transaction(self):
        async with self._lock:
            yield

    async def fetchval(self, sql, *args):
        s = " ".join(sql.split()).lower()
        if "insert into instant_alerts_sent" in s:
            uid, bot_id, job_id = args
            for a in self.alerts:
                if (a["telegram_id"], a["bot_id"], a["job_id"]) == (uid, bot_id, job_id):
                    return None
            aid = self._next_id
            self._next_id += 1
            self.alerts.append({
                "id": aid,
                "telegram_id": uid,
                "bot_id": bot_id,
                "job_id": job_id,
                "sent_at": datetime.now(timezone.utc),
            })
            return aid
        if "set free_instant_alerts_used = free_instant_alerts_used + 1" in s:
            uid, bot_id, limit = args
            u = self.users.get((uid, bot_id))
            if not u or u["used"] >= limit:
                return None
            u["used"] += 1
            return u["used"]
        if "set free_instant_alerts_paywall_shown = true" in s:
            uid, bot_id = args
            u = self.users.get((uid, bot_id))
            if not u or u["teaser"]:
                return None
            u["teaser"] = True
            return uid
        if "select max(sent_at)" in s:
            uid, bot_id = args
            times = [a["sent_at"] for a in self.alerts if a["telegram_id"] == uid and a["bot_id"] == bot_id]
            return max(times) if times else None
        raise AssertionError(f"Unexpected fetchval SQL: {s}")

    async def execute(self, sql, *args):
        s = " ".join(sql.split()).lower()
        if "delete from instant_alerts_sent where id =" in s:
            aid = args[0]
            self.alerts = [a for a in self.alerts if a["id"] != aid]
            return
        if "delete from instant_alerts_sent where telegram_id =" in s:
            uid, bot_id, job_id = args
            self.alerts = [a for a in self.alerts if (a["telegram_id"], a["bot_id"], a["job_id"]) != (uid, bot_id, job_id)]
            return
        if "free_instant_alerts_used = greatest(0" in s:
            uid, bot_id = args
            u = self.users[(uid, bot_id)]
            u["used"] = max(0, u["used"] - 1)
            return
        if "free_instant_alerts_paywall_shown = false" in s:
            uid, bot_id = args
            self.users[(uid, bot_id)]["teaser"] = False
            return
        raise AssertionError(f"Unexpected execute SQL: {s}")


async def _run_all():
    # 1. Allowlist parsing
    assert parse_int_id_set("") == set()
    assert parse_int_id_set("1, 2") == {1, 2}
    assert parse_int_id_set("1,abc") == set()
    assert parse_int_id_set("bad") == set()
    print("PASS parse_int_id_set")

    # 2. Night boundary IST (21:59=False, 22:00=True, 07:59=True, 08:00=False)
    # IST = UTC + 5:30
    assert is_silent_night_ist(datetime(2026, 12, 27, 16, 29, tzinfo=timezone.utc)) is False  # 21:59 IST
    assert is_silent_night_ist(datetime(2026, 12, 27, 16, 30, tzinfo=timezone.utc)) is True   # 22:00 IST
    assert is_silent_night_ist(datetime(2026, 12, 27, 2, 29, tzinfo=timezone.utc)) is True    # 07:59 IST
    assert is_silent_night_ist(datetime(2026, 12, 27, 2, 30, tzinfo=timezone.utc)) is False   # 08:00 IST
    print("PASS night_boundaries_ist")

    # 3. Concurrent claims never exceed limit + multi-tenant independence
    conn = _FakeConn()
    conn.users[(5187310177, 1)] = {"used": 0, "teaser": False}
    conn.users[(5187310177, 2)] = {"used": 0, "teaser": False}

    results = await asyncio.gather(*[claim_free_alert_slot(conn, 5187310177, 1, 100 + i, limit=5) for i in range(10)])
    claimed_slots = sorted(r for r in results if r is not None)
    assert claimed_slots == [1, 2, 3, 4, 5], f"Expected [1..5], got {claimed_slots}"
    assert conn.users[(5187310177, 1)]["used"] == 5
    # Bot 2 must still be completely untouched!
    assert conn.users[(5187310177, 2)]["used"] == 0
    assert await claim_free_alert_slot(conn, 5187310177, 2, 100, limit=5) == 1
    # Duplicate job on bot 2 consumes NO extra credit
    assert await claim_free_alert_slot(conn, 5187310177, 2, 100, limit=5) is None
    assert conn.users[(5187310177, 2)]["used"] == 1
    print("PASS concurrent_claims_and_multi_tenant")

    # 4. Definite rollback restores credit & deletes row
    await rollback_free_alert_slot(conn, 5187310177, 2, 100)
    assert conn.users[(5187310177, 2)]["used"] == 0
    assert not any(a["bot_id"] == 2 and a["job_id"] == 100 for a in conn.alerts)
    print("PASS definite_rollback")

    # 5. safe_send_message_with_outcome distinguishes definite vs ambiguous
    bot_forbidden = MagicMock()
    bot_forbidden.send_message = AsyncMock(side_effect=Forbidden("Forbidden: forbidden"))
    _, out_f = await safe_send_message_with_outcome(bot_forbidden, 123, "hi")
    assert out_f == "definite_failure"

    bot_bad = MagicMock()
    bot_bad.send_message = AsyncMock(side_effect=BadRequest("chat not found"))
    _, out_b = await safe_send_message_with_outcome(bot_bad, 123, "hi")
    assert out_b == "definite_failure"

    bot_to = MagicMock()
    bot_to.send_message = AsyncMock(side_effect=TimedOut("timed out"))
    _, out_t = await safe_send_message_with_outcome(bot_to, 123, "hi")
    assert out_t == "ambiguous"

    bot_ok = MagicMock()
    bot_ok.send_message = AsyncMock(return_value=MagicMock(message_id=42))
    msg_ok, out_ok = await safe_send_message_with_outcome(bot_ok, 123, "hi")
    assert msg_ok is not None and out_ok == "ok"
    print("PASS send_outcome_classification")

    # 6. Teaser fires once, rolls back on definite failure only
    assert await claim_teaser_slot(conn, 5187310177, 1) is True
    assert await claim_teaser_slot(conn, 5187310177, 1) is False
    await rollback_teaser_slot(conn, 5187310177, 1)
    assert await claim_teaser_slot(conn, 5187310177, 1) is True
    print("PASS teaser_once_ever")

    # 7. Pacing gap check (4h)
    now = datetime.now(timezone.utc)
    conn.alerts.append({"id": 999, "telegram_id": 777, "bot_id": 1, "job_id": 1, "sent_at": now - timedelta(hours=2)})
    assert await has_recent_free_alert(conn, 777, 1, 4, now) is True
    conn.alerts[-1]["sent_at"] = now - timedelta(hours=5)
    assert await has_recent_free_alert(conn, 777, 1, 4, now) is False
    print("PASS pacing_gap_4h")

    # 8. Copy & trust rules (no 'Sent before LinkedIn', no Unlock on 1-4, real company on teaser, dynamic price)
    job = {"title": "Backend Engineer", "company": "Razorpay", "role_category": "Backend", "location": "Bengaluru"}
    txt1, show1 = build_free_alert_copy(job=job, score=82, slot=1, limit=5, freshness="Posted 6 mins ago", deferred_count=2, price_val=149)
    assert show1 is False
    assert "linkedin" not in txt1.lower()
    assert "99" not in txt1
    assert "1/5" in txt1
    assert "9 AM digest" in txt1

    txt5, show5 = build_free_alert_copy(job=job, score=82, slot=5, limit=5, freshness="Posted 6 mins ago", price_val=149)
    assert show5 is True
    assert "149" in txt5
    assert "Cancel anytime in Settings" in txt5

    t_txt = build_teaser_copy(job=job, score=84, limit=5, freshness="Posted 4 mins ago", price_val=149)
    assert "Razorpay" in t_txt and "Backend Engineer" in t_txt
    assert "149" in t_txt and "99" not in t_txt
    assert "linkedin" not in t_txt.lower()
    assert "1 tap" not in t_txt.lower()
    assert "Cancel anytime in Settings" in t_txt
    print("PASS copy_and_trust_rules")

    # 9. Starvation transparency copy & Salesforce fixture compatibility
    st = format_free_preview_status(0, 5, 65)
    assert "0 of 5 used" in st and "65%+" in st
    sf_job = {
        "title": "Senior Salesforce Developer/Consultant (Health Cloud)",
        "location": "India - Bangalore, India - Hyderabad",
        "company_id": 10,
        "skills": ["Salesforce", "Apex", "LWC"],
        "min_yoe": 5,
        "posted_at": datetime.now(timezone.utc),
    }
    assert is_allowed_on_surface("instant", sf_job["title"], sf_job["location"], company_id=10).decision == DECISION_ALLOW
    sf_user = {"role_pref": "salesforce developer", "skills": ["Salesforce", "Apex", "LWC"], "experience_level": "5"}
    sf_match = compute_manual_job_match(sf_user, sf_job)
    assert sf_match["score"] >= 65 and not sf_match["missing_title_tech"], sf_match
    print(f"PASS salesforce_fixture (score={sf_match['score']})")

    # 10. Static eligibility respects blocked/bot/test allowlist/plan
    assert is_user_eligible_for_free_preview({"telegram_id": 1, "bot_id": 1, "plan": "free"}, allowed_bot_ids={1}, test_user_ids=set()) is True
    assert is_user_eligible_for_free_preview({"telegram_id": 1, "bot_id": 2, "plan": "free"}, allowed_bot_ids={1}, test_user_ids=set()) is False
    assert is_user_eligible_for_free_preview({"telegram_id": 1, "bot_id": 1, "plan": "trial"}, allowed_bot_ids={1}, test_user_ids=set()) is False
    assert is_user_eligible_for_free_preview({"telegram_id": 1, "bot_id": 1, "plan": "pro"}, allowed_bot_ids={1}, test_user_ids=set()) is False
    assert is_user_eligible_for_free_preview({"telegram_id": 1, "bot_id": 1, "plan": "free", "is_blocked": True}, allowed_bot_ids={1}, test_user_ids=set()) is False
    assert is_user_eligible_for_free_preview({"telegram_id": 1, "bot_id": 1, "plan": "free"}, allowed_bot_ids={1}, test_user_ids={99}) is False
    assert is_user_eligible_for_free_preview({"telegram_id": 99, "bot_id": 1, "plan": "free"}, allowed_bot_ids={1}, test_user_ids={99}) is True
    print("PASS eligibility_guards")

    print("\nALL RFC-019 TESTS PASSED!")


if __name__ == "__main__":
    asyncio.run(_run_all())
