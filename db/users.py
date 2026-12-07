"""
User CRUD operations for PostgreSQL.
"""
from datetime import datetime, timezone
from loguru import logger
from db.connection import get_pool


async def get_or_create_user(
    telegram_id: int,
    username: str | None = None,
    first_name: str | None = None,
    bot_id: int = 1,
) -> dict:
    """Get existing user for this bot or create a new one. Returns user record as dict.
    
    Scoped to (telegram_id, bot_id) so the same Telegram user is treated
    as a brand-new user on each Creator's bot — proper white-label isolation.
    """
    pool = get_pool()
    async with pool.acquire() as conn:
        # Try to get existing user scoped to this bot
        row = await conn.fetchrow(
            "SELECT * FROM users WHERE telegram_id = $1 AND bot_id = $2",
            telegram_id, bot_id
        )
        if row:
            return dict(row)

        # Create new user for this bot
        row = await conn.fetchrow(
            """
            INSERT INTO users (telegram_id, username, first_name, bot_id)
            VALUES ($1, $2, $3, $4)
            RETURNING *
            """,
            telegram_id,
            username,
            first_name,
            bot_id,
        )
        logger.info(f"New user created: {telegram_id} ({first_name}) on bot_id={bot_id}")
        return dict(row)


async def get_user(telegram_id: int, bot_id: int = 1) -> dict | None:
    """Get user by telegram_id scoped to the given bot. Returns None if not found."""
    pool = get_pool()
    async with pool.acquire() as conn:
        row = await conn.fetchrow(
            "SELECT * FROM users WHERE telegram_id = $1 AND bot_id = $2",
            telegram_id, bot_id
        )
        return dict(row) if row else None


async def update_user_profile(
    telegram_id: int,
    *,
    bot_id: int,
    skills: list[str] | None = None,
    location_pref: str | None = None,
    alert_time: str | None = None,
    experience_level: str | None = None,
    batch_year: int | None = None,
    role_pref: str | None = None,
    skills_need_review: bool | None = None,
    **kwargs,
) -> dict:
    """Update user profile fields. Only updates non-None values. Requires bot_id."""
    if bot_id is None:
        raise ValueError("bot_id is required for update_user_profile")
    pool = get_pool()
    updates = []
    values = []
    param_idx = 1

    if skills is not None:
        param_idx += 1
        updates.append(f"skills = ${param_idx}")
        values.append(skills)

    if experience_level is not None:
        param_idx += 1
        updates.append(f"experience_level = ${param_idx}")
        values.append(experience_level)

    if role_pref is not None:
        param_idx += 1
        updates.append(f"role_pref = ${param_idx}")
        values.append(role_pref)

    if location_pref is not None:
        param_idx += 1
        updates.append(f"location_pref = ${param_idx}")
        values.append(location_pref)

    if alert_time is not None:
        param_idx += 1
        updates.append(f"alert_time = ${param_idx}")
        values.append(alert_time)

    if batch_year is not None:
        param_idx += 1
        updates.append(f"batch_year = ${param_idx}")
        values.append(batch_year)

    if skills_need_review is not None:
        param_idx += 1
        updates.append(f"skills_need_review = ${param_idx}")
        values.append(skills_need_review)

    if not updates:
        return await get_user(telegram_id, bot_id=bot_id)

    updates.append("updated_at = NOW()")

    param_idx += 1
    sql = f"UPDATE users SET {', '.join(updates)} WHERE telegram_id = $1 AND bot_id = ${param_idx} RETURNING *"
    values.append(bot_id)

    async with pool.acquire() as conn:
        row = await conn.fetchrow(sql, telegram_id, *values)
        return dict(row) if row else None


async def update_resume(
    telegram_id: int, resume_text: str, filename: str, bot_id: int = 1, raw_bytes: bytes = None, resume_url: str = None
) -> dict:
    """Store extracted resume text and filename."""
    pool = get_pool()
    async with pool.acquire() as conn:
        row = await conn.fetchrow(
            """
            UPDATE users
            SET resume_text = $2, resume_filename = $3, resume_url = COALESCE($5, resume_url), updated_at = NOW()
            WHERE telegram_id = $1 AND bot_id = $4
            RETURNING *
            """,
            telegram_id,
            resume_text,
            filename,
            bot_id,
            resume_url,
        )
        return dict(row) if row else None


async def record_resume_consent(telegram_id: int, bot_id: int = 1) -> None:
    """Record consent timestamp for storing candidate resume per DPDP requirements."""
    pool = get_pool()
    async with pool.acquire() as conn:
        await conn.execute(
            "UPDATE users SET resume_consent_at = NOW() WHERE telegram_id = $1 AND bot_id = $2",
            telegram_id,
            bot_id,
        )


async def delete_user_resume(telegram_id: int, bot_id: int = 1) -> bool:
    """Purge stored resume text, filename, and URL from DB, and delete file from storage."""
    from services.storage import delete_resume
    pool = get_pool()
    async with pool.acquire() as conn:
        row = await conn.fetchrow(
            "SELECT resume_filename FROM users WHERE telegram_id = $1 AND bot_id = $2",
            telegram_id,
            bot_id,
        )
        if not row:
            return False

        filename = row.get("resume_filename")
        if filename:
            try:
                await delete_resume(telegram_id, filename)
            except Exception as e:
                logger.warning(f"Failed to delete resume file from storage: {e}")

        await conn.execute(
            """
            UPDATE users
            SET resume_text = NULL,
                resume_filename = NULL,
                resume_url = NULL,
                resume_consent_at = NULL,
                updated_at = NOW()
            WHERE telegram_id = $1 AND bot_id = $2
            """,
            telegram_id,
            bot_id,
        )
        return True


async def set_onboarded(telegram_id: int, bot_id: int) -> None:
    """Mark user as having completed onboarding for a specific bot."""
    if bot_id is None:
        raise ValueError("bot_id is required for set_onboarded")
    pool = get_pool()
    async with pool.acquire() as conn:
        await conn.execute(
            "UPDATE users SET is_onboarded = TRUE, updated_at = NOW() WHERE telegram_id = $1 AND bot_id = $2",
            telegram_id,
            bot_id,
        )


async def increment_cover_letter_count(telegram_id: int) -> int:
    """Increment cover letter counter. Returns new count."""
    pool = get_pool()
    async with pool.acquire() as conn:
        # Check if monthly reset is needed
        user = await conn.fetchrow(
            "SELECT cover_letters_used, cover_letters_reset FROM users WHERE telegram_id = $1",
            telegram_id,
        )
        if user:
            reset_date = user["cover_letters_reset"]
            now = datetime.now(timezone.utc)
            if reset_date and (now.month != reset_date.month or now.year != reset_date.year):
                # New month — reset counter
                await conn.execute(
                    """
                    UPDATE users SET cover_letters_used = 0,
                    cover_letters_reset = NOW() WHERE telegram_id = $1
                    """,
                    telegram_id,
                )

        row = await conn.fetchrow(
            """
            UPDATE users
            SET cover_letters_used = cover_letters_used + 1, updated_at = NOW()
            WHERE telegram_id = $1
            RETURNING cover_letters_used
            """,
            telegram_id,
        )
        return row["cover_letters_used"] if row else 0

async def increment_cover_letters_today(telegram_id: int) -> int:
    """Increment daily cover letter counter. Returns new count."""
    pool = get_pool()
    async with pool.acquire() as conn:
        row = await conn.fetchrow(
            """
            UPDATE users
            SET cover_letters_today = cover_letters_today + 1, updated_at = NOW()
            WHERE telegram_id = $1
            RETURNING cover_letters_today
            """,
            telegram_id,
        )
        return row["cover_letters_today"] if row else 0


async def increment_jobs_seen(telegram_id: int, count: int) -> int:
    """Increment daily jobs_seen_today. Returns new count."""
    pool = get_pool()
    async with pool.acquire() as conn:
        row = await conn.fetchrow(
            """
            UPDATE users
            SET jobs_seen_today = jobs_seen_today + $2, updated_at = NOW()
            WHERE telegram_id = $1
            RETURNING jobs_seen_today
            """,
            telegram_id,
            count
        )
        return row["jobs_seen_today"] if row else 0





async def update_user_plan(
    telegram_id: int, plan: str, expires_at: datetime | None = None
) -> dict:
    """Update user subscription plan."""
    pool = get_pool()
    async with pool.acquire() as conn:
        row = await conn.fetchrow(
            """
            UPDATE users
            SET plan = $2, plan_expires_at = $3, updated_at = NOW()
            WHERE telegram_id = $1
            RETURNING *
            """,
            telegram_id,
            plan,
            expires_at,
        )
        logger.info(f"User {telegram_id} upgraded to {plan}")
        return dict(row) if row else None


async def update_user_subscription(
    telegram_id: int, plan: str, expires_at: datetime | None,
    customer_id: str = None, subscription_id: str = None, status: str = 'active', bot_id: int = 1
) -> dict:
    """Update user subscription and razorpay details.
    
    On each successful charge (status='active'), Pro credits are refreshed:
    - hr_requests_left = 5  (5 HR contact lookups per month)
    - resume_reviews_left = 1  (1 human resume review per billing cycle)
    """
    pool = get_pool()
    async with pool.acquire() as conn:
        if status == 'active' and plan in ('pro', 'proplus', 'premium'):
            row = await conn.fetchrow(
                """
                UPDATE users
                SET plan = $2,
                    plan_expires_at = COALESCE($3, plan_expires_at),
                    razorpay_customer_id = COALESCE($4, razorpay_customer_id),
                    razorpay_subscription_id = COALESCE($5, razorpay_subscription_id),
                    subscription_status = $6,
                    is_trial = FALSE,
                    updated_at = NOW()
                WHERE telegram_id = $1 AND bot_id = $7
                RETURNING *
                """,
                telegram_id, plan, expires_at, customer_id, subscription_id, status, bot_id
            )
        else:
            row = await conn.fetchrow(
                """
                UPDATE users
                SET plan = $2,
                    plan_expires_at = COALESCE($3, plan_expires_at),
                    razorpay_customer_id = COALESCE($4, razorpay_customer_id),
                    razorpay_subscription_id = COALESCE($5, razorpay_subscription_id),
                    subscription_status = $6,
                    is_trial = FALSE,
                    updated_at = NOW()
                WHERE telegram_id = $1 AND bot_id = $7
                RETURNING *
                """,
                telegram_id, plan, expires_at, customer_id, subscription_id, status, bot_id
            )
        logger.info(f"User {telegram_id} subscription updated to {status} (Plan: {plan})")
        return dict(row) if row else None


async def reset_monthly_counters() -> int:
    """Reset cover letter counters for all users. Returns count of users reset."""
    pool = get_pool()
    async with pool.acquire() as conn:
        result = await conn.execute(
            """
            UPDATE users
            SET cover_letters_used = 0, cover_letters_reset = NOW()
            """
        )
        count = int(result.split()[-1])
        logger.info(f"Monthly counters reset for {count} users")
        return count





async def soft_delete_user(telegram_id: int) -> bool:
    """Soft delete user account to prevent trial abuse."""
    pool = get_pool()
    async with pool.acquire() as conn:
        result = await conn.execute(
            "UPDATE users SET is_deleted = TRUE WHERE telegram_id = $1", telegram_id
        )
        deleted = result == "UPDATE 1"
        if deleted:
            logger.info(f"User {telegram_id} soft deleted")
        return deleted

async def restore_user(telegram_id: int) -> bool:
    """Restore a soft-deleted user account."""
    pool = get_pool()
    async with pool.acquire() as conn:
        result = await conn.execute(
            "UPDATE users SET is_deleted = FALSE WHERE telegram_id = $1", telegram_id
        )
        restored = result == "UPDATE 1"
        if restored:
            logger.info(f"User {telegram_id} account restored")
        return restored


async def check_ats_limit(telegram_id: int, plan: str) -> tuple[bool, int]:
    """
    Check if user can run an ATS analysis.
    Free: 1/day. Pro: 5/day. Pro+: unlimited.
    Returns (can_run: bool, checks_used_today: int).
    """
    if plan in ("proplus", "premium"):
        return True, 0

    # Trial users get same ATS checks as Pro (5/day)
    daily_limit = 5 if plan in ("pro", "trial") else 1
    pool = get_pool()

    async with pool.acquire() as conn:
        row = await conn.fetchrow(
            "SELECT ats_checks_today, ats_checks_reset FROM users WHERE telegram_id = $1",
            telegram_id
        )
        if not row:
            return True, 0

        from datetime import date
        today = date.today()
        reset_date = row["ats_checks_reset"]

        # Reset counter if it's a new day
        if reset_date is None or reset_date < today:
            await conn.execute(
                "UPDATE users SET ats_checks_today = 0, ats_checks_reset = $1 WHERE telegram_id = $2",
                today, telegram_id
            )
            return True, 0

        used = row["ats_checks_today"] or 0
        return used < daily_limit, used


async def increment_ats_check(telegram_id: int) -> None:
    """Increment user's daily ATS check counter."""
    pool = get_pool()
    async with pool.acquire() as conn:
        await conn.execute(
            """
            UPDATE users
            SET ats_checks_today = COALESCE(ats_checks_today, 0) + 1,
                ats_checks_reset = CURRENT_DATE
            WHERE telegram_id = $1
            """,
            telegram_id
        )


async def get_all_users(bot_id: int | None = None) -> list[int]:
    """Return telegram_ids of all onboarded users (for broadcast).
    
    If bot_id is provided, only returns users belonging to that tenant bot.
    If bot_id is None, returns all users (super-admin use only).
    """
    pool = get_pool()
    async with pool.acquire() as conn:
        if bot_id is not None:
            rows = await conn.fetch(
                "SELECT telegram_id FROM users WHERE is_onboarded = TRUE AND bot_id = $1",
                bot_id
            )
        else:
            rows = await conn.fetch(
                "SELECT telegram_id FROM users WHERE is_onboarded = TRUE"
            )
        return [row["telegram_id"] for row in rows]


async def downgrade_expired_trials() -> None:
    """Downgrade users with expired trials or expired pro plans back to the 'free' plan."""
    pool = get_pool()
    async with pool.acquire() as conn:
        result = await conn.execute(
            """
            UPDATE users
            SET plan = 'free',
                is_trial = FALSE
            WHERE (plan = 'trial' AND is_trial = TRUE AND trial_expires_at <= NOW())
               OR (plan = 'pro' AND plan_expires_at IS NOT NULL AND plan_expires_at <= NOW())
            """
        )
        # result is a string like 'UPDATE N'
        updated_count = int(result.split()[-1]) if result.startswith("UPDATE") else 0
        if updated_count > 0:
            logger.info(f"Downgraded {updated_count} expired trials/plans to free plan.")


async def get_apply_smart_usage(telegram_id: int) -> dict:
    """Return how many Apply Smart generations the user has used today."""
    pool = get_pool()
    from datetime import date
    async with pool.acquire() as conn:
        row = await conn.fetchrow(
            "SELECT apply_smart_used, apply_smart_reset FROM users WHERE telegram_id = $1",
            telegram_id,
        )
        if not row:
            return {"used": 0}
        # Reset counter if last reset was on a previous date
        if row["apply_smart_reset"] != date.today():
            await conn.execute(
                "UPDATE users SET apply_smart_used = 0, apply_smart_reset = CURRENT_DATE WHERE telegram_id = $1",
                telegram_id,
            )
            return {"used": 0}
        return {"used": row["apply_smart_used"] or 0}


async def increment_apply_smart_used(telegram_id: int) -> None:
    """Increment the apply_smart_used counter for a user."""
    pool = get_pool()
    from datetime import date
    async with pool.acquire() as conn:
        await conn.execute(
            """
            UPDATE users
            SET apply_smart_used = COALESCE(apply_smart_used, 0) + 1,
                apply_smart_reset = CURRENT_DATE
            WHERE telegram_id = $1
            """,
            telegram_id,
        )


# ──────────────────────────────────────────────────────────────────────
# Concierge Resume Fix helpers
# ──────────────────────────────────────────────────────────────────────

async def set_manual_resume_flag(telegram_id: int, flag: bool, bot_id: int = 1) -> None:
    """Set or clear the needs_manual_resume flag for a user."""
    pool = get_pool()
    async with pool.acquire() as conn:
        await conn.execute(
            "UPDATE users SET needs_manual_resume = $2, updated_at = NOW() WHERE telegram_id = $1 AND bot_id = $3",
            telegram_id,
            flag,
            bot_id,
        )


async def save_raw_resume_bytes(telegram_id: int, raw_bytes: bytes, filename: str, bot_id: int = 1, resume_url: str = None) -> None:
    """Save the raw PDF bytes for admin manual processing, without replacing resume_text."""
    pool = get_pool()
    async with pool.acquire() as conn:
        await conn.execute(
            """
            UPDATE users
            SET resume_filename = $2, needs_manual_resume = TRUE, updated_at = NOW(), resume_url = COALESCE($4, resume_url)
            WHERE telegram_id = $1 AND bot_id = $3
            """,
            telegram_id,
            filename,
            bot_id,
            resume_url,
        )
    async with pool.acquire() as conn:
        await conn.execute(
            """
            UPDATE users
            SET resume_filename = $3, needs_manual_resume = TRUE, updated_at = NOW(), resume_url = COALESCE($5, resume_url)
            WHERE telegram_id = $1 AND bot_id = $4
            """,
            telegram_id,
            raw_bytes,
            filename,
            bot_id,
            resume_url,
        )


async def get_users_needing_manual_resume() -> list[dict]:
    """Return all users currently flagged for manual resume fixing."""
    pool = get_pool()
    async with pool.acquire() as conn:
        rows = await conn.fetch(
            """
            SELECT telegram_id, first_name, username, resume_filename, updated_at
            FROM users
            WHERE needs_manual_resume = TRUE
            ORDER BY updated_at ASC
            """
        )
        return [dict(r) for r in rows]


async def get_raw_resume_bytes(telegram_id: int, bot_id: int = 1) -> tuple[bytes | None, str | None]:
    """Return the raw resume bytes and filename for a given user."""
    pool = get_pool()
    async with pool.acquire() as conn:
        row = await conn.fetchrow(
            "SELECT raw_resume_bytes, resume_filename FROM users WHERE telegram_id = $1 AND bot_id = $2",
            telegram_id, bot_id
        )
        if not row:
            return None, None
        return row["raw_resume_bytes"], row["resume_filename"]


async def record_digest_delivery_outcome(telegram_id: int, bot_id: int, delivered_count: int) -> None:
    """Reset zero_digest_streak on delivery, or increment on an empty gated digest run."""
    if not telegram_id:
        return
    pool = get_pool()
    try:
        async with pool.acquire() as conn:
            if delivered_count > 0:
                await conn.execute(
                    "UPDATE users SET zero_digest_streak = 0, zero_digest_hint_shown = FALSE "
                    "WHERE telegram_id = $1 AND bot_id = $2",
                    telegram_id, bot_id,
                )
            else:
                await conn.execute(
                    "UPDATE users SET zero_digest_streak = COALESCE(zero_digest_streak, 0) + 1 "
                    "WHERE telegram_id = $1 AND bot_id = $2",
                    telegram_id, bot_id,
                )
    except Exception as e:
        logger.debug(f"Could not update zero_digest_streak for user {telegram_id}: {e}")


async def consume_zero_digest_hint(telegram_id: int, bot_id: int, min_days: int = 7) -> bool:
    """
    Atomically claim the one-time in-bot hint when a user has had >= min_days empty digests
    and has not seen the hint yet. Returns True if caller should display the hint.
    """
    if not telegram_id:
        return False
    pool = get_pool()
    try:
        async with pool.acquire() as conn:
            row = await conn.fetchrow(
                """
                UPDATE users
                SET zero_digest_hint_shown = TRUE
                WHERE telegram_id = $1
                  AND bot_id = $2
                  AND COALESCE(zero_digest_streak, 0) >= $3
                  AND COALESCE(zero_digest_hint_shown, FALSE) = FALSE
                RETURNING telegram_id
                """,
                telegram_id, bot_id, min_days,
            )
            return row is not None
    except Exception as e:
        logger.debug(f"Could not check zero_digest_hint for user {telegram_id}: {e}")
        return False


