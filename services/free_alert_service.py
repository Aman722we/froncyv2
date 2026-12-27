"""
RFC-019: First 5 Instant Alerts Free (B-008).

Single cohesive service owning ALL free instant-alert preview semantics:
  - Config parsing (bot_id allowlist, test user allowlist; empty/malformed -> safe off)
  - IST silent night window (22:00 <= t < 08:00)
  - Atomic claim + instant_alerts_sent dedupe insert in ONE transaction
  - Safe rollback ONLY on definite Telegram failures ('Forbidden', 'BadRequest')
  - Never roll back on ambiguous timeouts/network errors
  - 4-hour minimum pacing gap across overlapping crawls
  - Honest card copy (no 'Sent before LinkedIn', Apply first, no Unlock button on alerts 1-4)
  - Once-ever Alert #6 teaser showing REAL company, role, location, match %, Apply Now
  - Privacy-safe logging (NEVER logs job titles or user profile details)
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from loguru import logger

from utils.helpers import escape_md

_IST = ZoneInfo("Asia/Kolkata")


def parse_int_id_set(raw: str | None) -> set[int]:
    """
    Safely parse a comma-separated list of integer IDs (e.g. '1,2' or '5187310177').
    Empty or malformed entries fail safely to an empty set.
    """
    if not raw or not str(raw).strip():
        return set()
    result: set[int] = set()
    for part in str(raw).split(","):
        token = part.strip()
        if not token:
            continue
        if not token.isdigit():
            logger.warning(f"[FreePreview] Ignoring malformed ID token in allowlist: {token!r}")
            return set()
        result.add(int(token))
    return result


def is_silent_night_ist(now_utc: datetime | None = None) -> bool:
    """True strictly for 22:00 <= IST < 08:00 (tests: 21:59=False, 22:00=True, 07:59=True, 08:00=False)."""
    if now_utc is None:
        now_utc = datetime.now(timezone.utc)
    if now_utc.tzinfo is None:
        now_utc = now_utc.replace(tzinfo=timezone.utc)
    ist = now_utc.astimezone(_IST)
    return ist.hour >= 22 or ist.hour < 8


def is_user_eligible_for_free_preview(
    user: dict,
    *,
    allowed_bot_ids: set[int],
    test_user_ids: set[int],
) -> bool:
    """Check static eligibility for RFC-019 Free preview."""
    if (user.get("plan") or "free") != "free":
        return False
    bot_id = int(user.get("bot_id") or 1)
    if bot_id not in allowed_bot_ids:
        return False
    uid = int(user.get("telegram_id") or 0)
    if test_user_ids and uid not in test_user_ids:
        return False
    if user.get("is_blocked") or user.get("is_deleted"):
        return False
    if user.get("notify_instant_alerts") is False:
        return False
    return True


async def has_recent_free_alert(
    conn,
    telegram_id: int,
    bot_id: int,
    min_gap_hours: int = 4,
    now_utc: datetime | None = None,
) -> bool:
    """Return True if user already received an instant alert within `min_gap_hours` on this bot_id."""
    if now_utc is None:
        now_utc = datetime.now(timezone.utc)
    cutoff = now_utc - timedelta(hours=max(0, int(min_gap_hours)))
    last_sent = await conn.fetchval(
        """
        SELECT max(sent_at)
        FROM instant_alerts_sent
        WHERE telegram_id = $1 AND bot_id = $2
        """,
        telegram_id,
        bot_id,
    )
    if last_sent is None:
        return False
    if last_sent.tzinfo is None:
        last_sent = last_sent.replace(tzinfo=timezone.utc)
    return last_sent > cutoff


async def claim_free_alert_slot(
    conn,
    telegram_id: int,
    bot_id: int,
    job_id: int,
    limit: int = 5,
) -> int | None:
    """
    Atomically claim one free instant-alert slot AND insert the instant_alerts_sent dedupe row
    in a single DB transaction.

    Returns the NEW slot number (1..limit) from RETURNING, or None if:
      - limit already reached, OR
      - (telegram_id, bot_id, job_id) already exists in instant_alerts_sent.
    """
    async with conn.transaction():
        # First check/insert dedupe row so duplicate job never consumes a credit
        inserted = await conn.fetchval(
            """
            INSERT INTO instant_alerts_sent (telegram_id, bot_id, job_id)
            VALUES ($1, $2, $3)
            ON CONFLICT (telegram_id, bot_id, job_id) DO NOTHING
            RETURNING id
            """,
            telegram_id,
            bot_id,
            job_id,
        )
        if not inserted:
            return None

        new_slot = await conn.fetchval(
            """
            UPDATE users
            SET free_instant_alerts_used = free_instant_alerts_used + 1
            WHERE telegram_id = $1
              AND bot_id = $2
              AND free_instant_alerts_used < $3
            RETURNING free_instant_alerts_used
            """,
            telegram_id,
            bot_id,
            int(limit),
        )
        if new_slot is None:
            # Undo dedupe insert inside same transaction by deleting it (never consume credit if over limit)
            await conn.execute(
                "DELETE FROM instant_alerts_sent WHERE id = $1",
                inserted,
            )
            return None
        return int(new_slot)


async def rollback_free_alert_slot(
    conn,
    telegram_id: int,
    bot_id: int,
    job_id: int,
) -> None:
    """
    Roll back a claimed free alert slot ONLY on definite Telegram send failures
    (Forbidden / BadRequest). Never call this on ambiguous timeouts!
    """
    async with conn.transaction():
        await conn.execute(
            """
            DELETE FROM instant_alerts_sent
            WHERE telegram_id = $1 AND bot_id = $2 AND job_id = $3
            """,
            telegram_id,
            bot_id,
            job_id,
        )
        await conn.execute(
            """
            UPDATE users
            SET free_instant_alerts_used = GREATEST(0, free_instant_alerts_used - 1)
            WHERE telegram_id = $1 AND bot_id = $2
            """,
            telegram_id,
            bot_id,
        )


async def claim_teaser_slot(conn, telegram_id: int, bot_id: int) -> bool:
    """Atomically claim the once-ever Alert #6 teaser slot."""
    claimed = await conn.fetchval(
        """
        UPDATE users
        SET free_instant_alerts_paywall_shown = TRUE
        WHERE telegram_id = $1
          AND bot_id = $2
          AND COALESCE(free_instant_alerts_paywall_shown, FALSE) = FALSE
        RETURNING telegram_id
        """,
        telegram_id,
        bot_id,
    )
    return bool(claimed)


async def rollback_teaser_slot(conn, telegram_id: int, bot_id: int) -> None:
    """Roll back once-ever teaser flag ONLY on definite Telegram failures."""
    await conn.execute(
        """
        UPDATE users
        SET free_instant_alerts_paywall_shown = FALSE
        WHERE telegram_id = $1 AND bot_id = $2
        """,
        telegram_id,
        bot_id,
    )


def format_free_preview_status(used: int, limit: int = 5, min_score: int = 65) -> str:
    """Honest starvation-transparent status line for Settings / status screens."""
    safe_used = max(0, min(int(used or 0), int(limit)))
    return (
        f"Free instant alerts: {safe_used} of {int(limit)} used. "
        f"We only send strong matches ({int(min_score)}%+), so this can take days."
    )


def build_free_alert_copy(
    *,
    job: dict,
    score: int,
    slot: int,
    limit: int,
    freshness: str,
    deferred_count: int = 0,
    price_val: int | float | None = None,
) -> tuple[str, bool]:
    """
    Build honest MarkdownV2 copy for Free Instant Alert X/5.
    Returns (text, show_unlock_button).
      - Alerts 1..limit-1: NO Unlock button, NO 'Sent before LinkedIn', NO urgency language.
      - Alert limit/limit (5/5): factual completion line + Unlock button with live price.
    """
    title = escape_md(job.get("title") or "New Job")
    company = escape_md(job.get("company") or "Company")
    role_cat = escape_md(job.get("role_category") or "Software Engineering")
    raw_loc = (job.get("location") or "").strip()
    loc_text = escape_md(raw_loc or "Location unspecified")

    lines = [
        rf"⚡ *FREE INSTANT ALERT \({slot}/{limit}\)*",
        "",
        f"*{title}* @ *{company}*",
        f"💡 *Role Category:* {role_cat}",
        f"📍 {loc_text}",
        f"🎯 *{int(score)}% Match*",
        f"🕐 {escape_md(freshness)}",
    ]
    if deferred_count > 0:
        lines.append(f"\n_More matches will be in your 9 AM digest\\._")

    show_unlock = slot >= limit
    if show_unlock:
        lines.append(f"\n_{slot} of {limit} free instant alerts used\\._")
        if price_val:
            p_str = escape_md(f"₹{int(price_val)}/month")
            lines.append(f"Pro: *{p_str}* — Renews monthly · Cancel anytime in Settings\\.")
        else:
            lines.append("Renews monthly · Cancel anytime in Settings\\.")

    return "\n".join(lines), show_unlock


def build_teaser_copy(
    *,
    job: dict,
    score: int,
    limit: int,
    freshness: str,
    price_val: int | float | None = None,
) -> str:
    """
    Build honest once-ever Alert #6 teaser.
    SHOWS the real company, role title, location, match %, and honest freshness.
    Never withholds public job data or claims urgency.
    """
    title = escape_md(job.get("title") or "New Job")
    company = escape_md(job.get("company") or "Company")
    role_cat = escape_md(job.get("role_category") or "Software Engineering")
    raw_loc = (job.get("location") or "").strip()
    loc_text = escape_md(raw_loc or "Location unspecified")

    if price_val:
        p_str = escape_md(f"₹{int(price_val)}/month")
        billing = f"Pro: *{p_str}* — Renews monthly · Cancel anytime in Settings\\."
    else:
        billing = "Renews monthly · Cancel anytime in Settings\\."

    return "\n".join([
        f"🔔 *New Matching Role \\({limit} of {limit} free alerts used\\)*",
        "",
        f"*{title}* @ *{company}*",
        f"💡 *Role Category:* {role_cat}",
        f"📍 {loc_text}",
        f"🎯 *{int(score)}% Match*",
        f"🕐 {escape_md(freshness)}",
        "",
        "_You've used your free instant alerts\\. This role is shared below and will also stay eligible for your normal 9 AM digest\\._",
        billing,
    ])
