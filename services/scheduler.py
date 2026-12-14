"""
APScheduler setup — daily alerts, evening digest, weekly scorecard.
Scraping has been removed. All jobs are manually curated via the admin panel.
"""
import asyncio
import hashlib
import math
from apscheduler.schedulers.asyncio import AsyncIOScheduler
from apscheduler.triggers.cron import CronTrigger
from loguru import logger
from bot_registry import get_app_for_bot_id
from utils.error_alert import send_error_alert
from db.connection import get_pool
from config import settings


scheduler = AsyncIOScheduler()

# Store reference to bot application for sending alerts
_bot_app = None


def set_bot_app(app):
    """Store bot application reference for sending alert messages."""
    global _bot_app
    _bot_app = app



def _daily_tiebreaker(user_id: int, today_str: str, job_id: int) -> int:
    """Deterministic daily rotation key per (user, date, job) so no fixed user always loses ties."""
    digest = hashlib.sha256(f"{today_str}:{user_id}:{job_id}".encode("utf-8")).digest()
    return int.from_bytes(digest[:4], "big")


def _compute_matched_new_24h(jobs: list[dict], now_utc) -> dict:
    """Count jobs among the actually delivered set discovered or posted within the last 24h."""
    from datetime import timedelta, timezone
    cutoff = now_utc - timedelta(hours=24)
    total = 0
    remote = 0
    for j in jobs:
        ts = j.get("first_seen_at") or j.get("posted_at")
        if ts is None:
            continue
        if ts.tzinfo is None:
            ts = ts.replace(tzinfo=timezone.utc)
        if ts >= cutoff:
            total += 1
            loc_str = (j.get("location") or "").lower()
            wp = (j.get("workplace_type") or "").lower()
            if "remote" in wp or "remote" in loc_str:
                remote += 1
    return {"total": total, "remote": remote}


def _apply_digest_repeat_cap(
    user_entries: list[dict],
    max_share: float,
    today_str: str,
) -> dict[tuple[int, int], list[dict]]:
    """
    Fairly cap any single unfollowed job to at most max(2, ceil(N * max_share)) digests in a batch.
    - Never drops jobs in small batches (1 or 2 users) because cap floor is 2.
    - Never evicts a followed company or removes a job if doing so would leave a user with < 2 jobs.
    - Ranks claimants by (match_score DESC, deterministic daily rotation DESC) and backfills evicted
      slots from each user's remaining eligible candidates.
    Returns mapping (telegram_id, bot_id) -> final list of jobs (up to entry['limit']).
    """
    n_users = len(user_entries)
    if n_users == 0:
        return {}

    max_per_job = max(2, math.ceil(n_users * max_share))
    assigned: dict[tuple[int, int], list[dict]] = {}
    remaining: dict[tuple[int, int], list[dict]] = {}
    limits: dict[tuple[int, int], int] = {}
    follows_by_key: dict[tuple[int, int], set[int]] = {}

    for entry in user_entries:
        u = entry["user"]
        key = (u["telegram_id"], entry.get("bot_id", u.get("bot_id", 1)))
        lim = entry["limit"]
        cands = list(entry["candidates"])
        assigned[key] = cands[:lim]
        remaining[key] = cands[lim:]
        limits[key] = lim
        follows_by_key[key] = entry.get("follows") or set()

    # Track total appearances across assigned digests
    from collections import defaultdict
    job_claimants: dict[int, list[tuple[tuple[int, int], dict]]] = defaultdict(list)
    for key, jobs in assigned.items():
        for j in jobs:
            job_claimants[j["id"]].append((key, j))

    # Process most heavily overlapping jobs first
    over_cap_ids = sorted(
        [jid for jid, cl in job_claimants.items() if len(cl) > max_per_job],
        key=lambda jid: len(job_claimants[jid]),
        reverse=True,
    )

    for jid in over_cap_ids:
        claimants = job_claimants[jid]
        if len(claimants) <= max_per_job:
            continue

        # Followers keep the job regardless; unfollowed claimants compete fairly
        kept_followers = [(k, j) for k, j in claimants if j.get("company_id") in follows_by_key[k]]
        competitors = [(k, j) for k, j in claimants if j.get("company_id") not in follows_by_key[k]]
        unfollowed_slots = max(0, max_per_job - len(kept_followers))

        competitors.sort(
            key=lambda item: (item[1].get("_match_score", 0), _daily_tiebreaker(item[0][0], today_str, jid)),
            reverse=True,
        )

        # Try evicting excess lowest-ranked competitors where doing so keeps >= 2 total jobs
        for key, _ in competitors[unfollowed_slots:]:
            cur_list = assigned[key]
            rem_list = remaining[key]
            if len(cur_list) + len(rem_list) <= 2:
                continue  # Bypass cap to avoid starving users with 1-2 matches

            # Remove jid and promote first remaining backup that isn't already over cap
            assigned[key] = [x for x in cur_list if x["id"] != jid]
            while len(assigned[key]) < limits[key] and rem_list:
                nxt = rem_list.pop(0)
                if len(job_claimants[nxt["id"]]) < max_per_job or nxt.get("company_id") in follows_by_key[key]:
                    assigned[key].append(nxt)
                    job_claimants[nxt["id"]].append((key, nxt))
                    break

    return assigned


async def _send_daily_alerts():
    """Background task: send daily job digest to all users at their alert time."""
    try:
        from db.connection import get_pool

        from datetime import datetime, timedelta, timezone
        from zoneinfo import ZoneInfo

        # Get current time in IST (e.g. "13:00")
        ist = ZoneInfo('Asia/Kolkata')
        now_ist = datetime.now(ist)
        now_utc = datetime.now(timezone.utc)
        today_str = now_ist.strftime("%Y-%m-%d")
        # ⚠️ TEST MODE: round to nearest 5-minute slot (normally 10)
        minute = (now_ist.minute // 5) * 5
        current_time_str = f"{now_ist.hour:02d}:{minute:02d}"

        logger.info(f"📬 Checking daily job alerts for time slot: {current_time_str} IST...")
        pool = get_pool()

        async with pool.acquire() as conn:
            # Get all users who should receive alerts at this specific hour
            users = await conn.fetch(
                """
                SELECT telegram_id, bot_id, skills, location_pref, plan,
                       experience_level, batch_year, role_pref, is_trial, trial_expires_at,
                       silent_night_mode, is_blocked, alerts_paused_until
                FROM users
                WHERE is_onboarded = TRUE AND alert_time = $1
                AND (is_deleted IS NULL OR is_deleted = FALSE)
                AND (is_blocked IS NULL OR is_blocked = FALSE)
                AND (notify_daily_digest IS NULL OR notify_daily_digest = TRUE)
                AND (alerts_paused_until IS NULL OR alerts_paused_until < NOW())
                """,
                current_time_str
            )

        global _bot_app
        if not _bot_app:
            from bot_registry import get_primary_app
            _bot_app = get_primary_app()
        if not _bot_app:
            logger.warning("Bot app not set — cannot send alerts")
            return

        sent_count = 0
        from db.manual_jobs import (
            get_personalized_manual_jobs,
            get_digest_candidates,
            get_seen_jobs,
            log_jobs_sent,
            save_daily_feed_snapshot,
            count_manual_jobs,
            count_new_jobs_since,
        )
        from db.users import record_digest_delivery_outcome
        from utils.helpers import get_effective_plan
        from db.company_prefs import load_all_active_company_prefs
        from utils.visibility import is_job_visible_to_user
        from utils.messages import format_daily_feed_message
        from utils import keyboards
        from utils.safe_send import safe_send_message

        # Total count is needed for the "+X more jobs" footer
        total_active_jobs = await count_manual_jobs()
        all_user_mutes, all_user_follows = await load_all_active_company_prefs()
        use_gates = getattr(settings, "DIGEST_QUALITY_GATES", False)

        if not use_gates:
            # Legacy behavior preserved identically when DIGEST_QUALITY_GATES is False
            for user in users:
                try:
                    user_record = dict(user)
                    plan = get_effective_plan(user_record)
                    bot_id = user.get("bot_id", 1)
                    user_dict = {
                        "telegram_id": user["telegram_id"],
                        "bot_id": bot_id,
                        "skills": user.get("skills") or [],
                        "location_pref": user.get("location_pref") or "remote",
                        "plan": plan,
                        "experience_level": user.get("experience_level") or "0",
                        "batch_year": user.get("batch_year"),
                        "role_pref": user.get("role_pref") or "fullstack",
                    }

                    feed_limit = 8 if plan in ("pro", "proplus", "premium", "trial") else 5
                    jobs = await get_personalized_manual_jobs(user_dict, limit=feed_limit, bot_id=bot_id)
                    if not jobs:
                        continue

                    u_mutes = all_user_mutes.get(user["telegram_id"], set())
                    u_follows = all_user_follows.get(user["telegram_id"], set())
                    jobs = [j for j in jobs if is_job_visible_to_user(user_dict, j, u_mutes, u_follows, context="digest", now_utc=now_ist)]
                    if not jobs:
                        continue

                    if u_follows:
                        jobs.sort(key=lambda j: (0 if j.get("company_id") in u_follows else 1))

                    new_jobs = await count_new_jobs_since(now_utc - timedelta(hours=24))
                    pro_delivered = 0
                    pro_sent_map = {}
                    if plan == "free":
                        from db.tracker import count_pro_delivered_jobs, get_pro_earliest_sent_map
                        jids = [j["id"] for j in jobs]
                        pro_delivered, pro_sent_map = await asyncio.gather(
                            count_pro_delivered_jobs(jids),
                            get_pro_earliest_sent_map(jids),
                        )

                    msg = format_daily_feed_message(jobs, plan, total_active_jobs, user=user_dict, new_jobs=new_jobs, pro_delivered_count=pro_delivered, pro_sent_map=pro_sent_map, now_utc=now_utc)
                    kb = keyboards.daily_feed_keyboard(jobs, plan)

                    target_app = get_app_for_bot_id(bot_id) or _bot_app
                    is_night = (now_ist.hour >= 22 or now_ist.hour < 8)
                    silent_delivery = is_night and user.get("silent_night_mode", True)

                    sent_msg = await safe_send_message(
                        bot=target_app.bot,
                        chat_id=user["telegram_id"],
                        text=msg,
                        reply_markup=kb,
                        parse_mode="MarkdownV2",
                        disable_notification=silent_delivery,
                        disable_web_page_preview=True,
                        bot_id=bot_id,
                    )
                    if sent_msg:
                        sent_count += 1
                        await save_daily_feed_snapshot(user["telegram_id"], [j["id"] for j in jobs], bot_id=bot_id, now_utc=now_utc)
                except Exception as e:
                    logger.error(f"Failed to send alert to {user['telegram_id']}: {e}")

            logger.info(f"📬 Daily alerts sent to {sent_count}/{len(users)} users")
            return

        # RFC-015 Release 1 gated pipeline
        user_entries = []
        for user in users:
            try:
                user_record = dict(user)
                plan = get_effective_plan(user_record)
                bot_id = user.get("bot_id", 1)
                uid = user["telegram_id"]
                user_dict = {
                    "telegram_id": uid,
                    "bot_id": bot_id,
                    "skills": user.get("skills") or [],
                    "location_pref": user.get("location_pref") or "all",
                    "plan": plan,
                    "experience_level": user.get("experience_level") or "0",
                    "batch_year": user.get("batch_year"),
                    "role_pref": user.get("role_pref") or "fullstack",
                    "is_blocked": user.get("is_blocked", False),
                    "alerts_paused_until": user.get("alerts_paused_until"),
                }
                feed_limit = 8 if plan in ("pro", "proplus", "premium", "trial") else 5
                u_mutes = all_user_mutes.get(uid, set())
                u_follows = all_user_follows.get(uid, set())
                seen_ids = await get_seen_jobs(uid, bot_id=bot_id)

                res = await get_digest_candidates(
                    user=user_dict,
                    seen_job_ids=seen_ids,
                    exclude_sent_within_days=3,
                    user_follows=u_follows,
                    bot_id=bot_id,
                    now_utc=now_utc,
                )
                visible_cands = [
                    j for j in res["jobs"]
                    if is_job_visible_to_user(user_dict, j, u_mutes, u_follows, context="digest", now_utc=now_ist)
                ]
                st = res["stats"]
                logger.info(
                    f"[DigestGates] user={uid} raw={st['raw']} age={st['after_age']} agg={st['after_agg']} "
                    f"loc={st['after_loc']} role={st['after_role']} score={st['after_score']} "
                    f"suppress={st['after_suppress']} dedupe={st['after_dedupe']} visible={len(visible_cands)}"
                )
                user_entries.append({
                    "raw_user": user,
                    "user": user_dict,
                    "plan": plan,
                    "bot_id": bot_id,
                    "limit": feed_limit,
                    "follows": u_follows,
                    "candidates": visible_cands,
                })
            except Exception as e:
                logger.error(f"Failed preparing gated digest for {user['telegram_id']}: {e}")

        assigned_map = _apply_digest_repeat_cap(
            user_entries=user_entries,
            max_share=float(settings.DIGEST_MAX_JOB_SHARE),
            today_str=today_str,
        )

        for entry in user_entries:
            uid = entry["user"]["telegram_id"]
            bot_id = entry["bot_id"]
            plan = entry["plan"]
            jobs = assigned_map.get((uid, bot_id), [])
            try:
                if not jobs:
                    logger.info(f"[DigestSkipped] user={uid} reason=zero_matches")
                    await record_digest_delivery_outcome(uid, bot_id, 0)
                    continue

                new_jobs = _compute_matched_new_24h(jobs, now_utc)
                pro_delivered = 0
                pro_sent_map = {}
                if plan == "free":
                    from db.tracker import count_pro_delivered_jobs, get_pro_earliest_sent_map
                    jids = [j["id"] for j in jobs]
                    pro_delivered, pro_sent_map = await asyncio.gather(
                        count_pro_delivered_jobs(jids),
                        get_pro_earliest_sent_map(jids),
                    )

                msg = format_daily_feed_message(
                    jobs, plan, total_active_jobs,
                    user=entry["user"], new_jobs=new_jobs, pro_delivered_count=pro_delivered,
                    pro_sent_map=pro_sent_map, now_utc=now_utc,
                )
                kb = keyboards.daily_feed_keyboard(jobs, plan)

                target_app = get_app_for_bot_id(bot_id) or _bot_app
                is_night = (now_ist.hour >= 22 or now_ist.hour < 8)
                silent_delivery = is_night and entry["raw_user"].get("silent_night_mode", True)

                sent_msg = await safe_send_message(
                    bot=target_app.bot,
                    chat_id=uid,
                    text=msg,
                    reply_markup=kb,
                    parse_mode="MarkdownV2",
                    disable_notification=silent_delivery,
                    disable_web_page_preview=True,
                    bot_id=bot_id,
                )
                if sent_msg:
                    sent_count += 1
                    job_ids_sent = [j["id"] for j in jobs]
                    await log_jobs_sent(uid, job_ids_sent, bot_id=bot_id, source="feed")
                    await save_daily_feed_snapshot(uid, job_ids_sent, bot_id=bot_id, now_utc=now_utc)
                    await record_digest_delivery_outcome(uid, bot_id, len(jobs))
                    scores = [j.get("_match_score") for j in jobs]
                    logger.info(f"[DigestDelivered] user={uid} count={len(jobs)} scores={scores}")
            except Exception as e:
                logger.error(f"Failed to send gated digest to {uid}: {e}")

        logger.info(f"📬 Daily alerts sent to {sent_count}/{len(users)} users (gated=True)")

    except Exception as e:
        logger.error(f"❌ Daily alert job failed: {e}")
        if _bot_app:
            try:
                await send_error_alert(_bot_app.bot, "Scheduler — _send_daily_alerts", e)
            except Exception:
                pass






async def _process_reminders():
    """Check for pending follow-up reminders and send them."""
    try:
        from db.connection import get_pool
        from telegram import InlineKeyboardMarkup, InlineKeyboardButton
        from utils.messages import escape_md
        
        logger.info("⏰ Processing follow-up reminders...")
        pool = get_pool()

        async with pool.acquire() as conn:
            reminders = await conn.fetch(
                """
                SELECT r.id, r.telegram_id, r.application_id,
                       a.job_id, j.company, j.title, u.plan
                FROM reminders r
                JOIN applications a ON r.application_id = a.id
                JOIN jobs j ON a.job_id = j.id
                JOIN users u ON r.telegram_id = u.telegram_id
                WHERE r.sent = FALSE AND r.remind_at <= NOW()
                """
            )

        global _bot_app
        if not _bot_app:
            from bot_registry import get_primary_app
            _bot_app = get_primary_app()
        if not _bot_app:
            return

        sent = 0
        async with pool.acquire() as conn:
            for r in reminders:
                if r["plan"] != "pro":
                    await conn.execute("UPDATE reminders SET sent = TRUE WHERE id = $1", r["id"])
                    continue
                    
                msg = (
                    f"⏰ *Follow\\-up Reminder*\n\n"
                    f"It's been 3 days since you applied to *{escape_md(r['company'])}* for the *{escape_md(r['title'])}* role\\.\n\n"
                    "Consider sending a brief follow\\-up message to the hiring manager to reiterate your interest\\."
                )
                kb = InlineKeyboardMarkup([
                    [InlineKeyboardButton("📋 View Application", callback_data=f"job_view_{r['job_id']}")]
                ])
                try:
                    await (get_app_for_bot_id(r.get("bot_id", 1)) or _bot_app).bot.send_message(
                        chat_id=r["telegram_id"],
                        text=msg,
                        parse_mode="MarkdownV2",
                        reply_markup=kb
                    )
                    await conn.execute("UPDATE reminders SET sent = TRUE WHERE id = $1", r["id"])
                    sent += 1
                except Exception as e:
                    logger.error(f"Failed to send reminder for {r['telegram_id']}: {e}")

        logger.info(f"⏰ Follow-up reminders sent: {sent}")
        
    except Exception as e:
        logger.error(f"❌ Process reminders failed: {e}")
        if _bot_app:
            try:
                await send_error_alert(_bot_app.bot, "Scheduler — _process_reminders", e)
            except Exception:
                pass

async def _send_weekly_digest():
    """Friday scorecard: rich weekly stats for ALL onboarded users.
    Shows jobs viewed, saved, applied this week + top skill gap tip."""
    try:
        from db.connection import get_pool
        from db.tracker import get_weekly_scorecard
        from db.manual_jobs import get_manual_jobs
        from telegram import InlineKeyboardMarkup, InlineKeyboardButton
        from utils.messages import escape_md

        logger.info("📊 Sending Friday scorecard...")
        pool = get_pool()

        async with pool.acquire() as conn:
            users = await conn.fetch(
                """SELECT telegram_id, bot_id, skills, first_name
                   FROM users
                   WHERE is_onboarded = TRUE
                   AND (is_deleted IS NULL OR is_deleted = FALSE)
                   AND (is_blocked IS NULL OR is_blocked = FALSE)
                   AND (alerts_paused_until IS NULL OR alerts_paused_until < NOW())
                   AND notify_weekly_scorecard IS TRUE"""
            )

        global _bot_app
        if not _bot_app:
            from bot_registry import get_primary_app
            _bot_app = get_primary_app()
        if not _bot_app:
            return

        # Pre-load sample jobs for skill gap analysis (once, shared across all users)
        try:
            sample_jobs = await get_manual_jobs(limit=30)
        except Exception:
            sample_jobs = []

        sent = 0
        for u in users:
            telegram_id = u["telegram_id"]
            first_name  = escape_md(u["first_name"] or "there")
            user_skills  = {s.lower() for s in (u["skills"] or [])}
            try:
                stats = await get_weekly_scorecard(telegram_id, bot_id=u.get("bot_id", 1))
                viewed  = stats["viewed"]
                saved   = stats["saved"]
                applied = stats["applied"]

                # Skip users who weren't active at all this week
                if viewed == 0 and saved == 0 and applied == 0:
                    continue

                # ── Skill gap tip ────────────────────────────────────────
                skill_tip_line = ""
                try:
                    missing: dict[str, int] = {}
                    for job in sample_jobs:
                        for sk in [s.lower() for s in (job.get("skills") or [])]:
                            if sk not in user_skills:
                                missing[sk] = missing.get(sk, 0) + 1
                    if missing and sample_jobs:
                        top_sk, cnt = max(missing.items(), key=lambda x: x[1])
                        pct = round((cnt / len(sample_jobs)) * 100)
                        if pct >= 30:
                            skill_tip_line = (
                                f"\n💡 *Skill Insight:* {pct}% of current openings require "
                                rf"*{escape_md(top_sk.title())}*\. "
                                r"Adding it could unlock significantly more matches\."
                            )
                except Exception:
                    pass

                # ── Build scorecard message ──────────────────────────────
                msg = (
                    rf"📊 *Hey {first_name}\! Your Week in Review* 🎯\n"
                    "━━━━━━━━━━━━━━━━━━\n\n"
                    f"👀 *{viewed}* jobs viewed\n"
                    f"💾 *{saved}* jobs saved\n"
                    f"✅ *{applied}* applications tracked\n"
                    "━━━━━━━━━━━━━━━━━━\n"
                )

                if applied >= 5:
                    msg += "\n" r"🔥 *Incredible hustle this week\! Keep it up\.* 🚀"
                elif applied >= 2:
                    msg += "\n" r"💪 *Solid week\! Consistency is what gets you hired\.*"
                elif applied == 1:
                    msg += "\n" r"🌱 *Good start\! Try to track 3\+ applications next week\.*"
                else:
                    msg += "\n" r"👋 *Don't forget to track your applications\! Every tap counts\.*"

                msg += skill_tip_line

                kb = InlineKeyboardMarkup([
                    [InlineKeyboardButton("📅 Open Daily Feed",  callback_data="menu_daily")],
                    [InlineKeyboardButton("📋 Open Tracker",     callback_data="tracker")],
                ])

                await (get_app_for_bot_id(u.get("bot_id", 1)) or _bot_app).bot.send_message(
                        chat_id=telegram_id,
                    text=msg,
                    parse_mode="MarkdownV2",
                    reply_markup=kb
                )
                sent += 1
            except Exception as e:
                logger.error(f"Failed to send Friday scorecard to {telegram_id}: {e}")

        logger.info(f"📊 Friday scorecard sent to {sent} users.")

    except Exception as e:
        logger.error(f"❌ Send weekly digest failed: {e}")
        if _bot_app:
            try:
                await send_error_alert(_bot_app.bot, "Scheduler — _send_weekly_digest", e)
            except Exception:
                pass


async def _downgrade_expired_trials_job():
    """Downgrade users with expired trials to 'free' plan."""
    try:
        from db.users import downgrade_expired_trials
        logger.info("🧹 Checking for expired trials...")
        await downgrade_expired_trials()
    except Exception as e:
        logger.error(f"❌ Failed to downgrade expired trials: {e}")
        if _bot_app:
            try:
                await send_error_alert(_bot_app.bot, "Scheduler — _downgrade_expired_trials_job", e)
            except Exception:
                pass


async def _cleanup_old_manual_jobs():
    """Soft-delete manual jobs older than configured retention period (default 14 days)."""
    try:
        from db.manual_jobs import cleanup_old_manual_jobs
        from config import settings
        logger.info(f"🧹 Running manual jobs cleanup (older than {settings.JOB_RETENTION_DAYS} days)...")
        deleted = await cleanup_old_manual_jobs(days=settings.JOB_RETENTION_DAYS)
        logger.info(f"🧹 Cleanup complete: deactivated {deleted} old manual jobs (older than {settings.JOB_RETENTION_DAYS} days).")
    except Exception as e:
        logger.error(f"❌ Failed to cleanup old manual jobs: {e}")
        if _bot_app:
            try:
                await send_error_alert(_bot_app.bot, "Scheduler — _cleanup_old_manual_jobs", e)
            except Exception:
                pass



async def _send_evening_digest():
    """Daily 6:30 PM IST consolidated digest.
    Bundles saved jobs reminders (#5 Unfinished Business) AND due follow-ups
    into a SINGLE message per user — replaces the old hourly _process_reminders."""
    try:
        from db.jobs import get_saved_jobs, get_users_with_saved_jobs
        from db.tracker import get_due_followups, mark_reminders_sent
        from utils.messages import escape_md
        from utils.keyboards import saved_jobs_keyboard
        from telegram import InlineKeyboardMarkup, InlineKeyboardButton

        logger.info("🌆 Running 6:30 PM evening digest...")

        global _bot_app
        if not _bot_app:
            from bot_registry import get_primary_app
            _bot_app = get_primary_app()
        if not _bot_app:
            logger.warning("Bot app not set — cannot send evening digest")
            return

        pool = get_pool()

        # Collect ALL users who have either saved jobs OR due follow-ups
        async with pool.acquire() as conn:
            candidate_rows = await conn.fetch(
                """
                SELECT DISTINCT u.telegram_id, u.bot_id, u.notify_evening_digest
                FROM users u
                WHERE u.is_onboarded = TRUE
                  AND (u.is_deleted IS NULL OR u.is_deleted = FALSE)
                  AND (u.is_blocked IS NULL OR u.is_blocked = FALSE)
                  AND (u.alerts_paused_until IS NULL OR u.alerts_paused_until < NOW())
                  AND (
                      (EXISTS (SELECT 1 FROM saved_jobs sj WHERE sj.telegram_id = u.telegram_id) AND u.notify_evening_digest IS TRUE)
                   OR EXISTS (SELECT 1 FROM reminders r WHERE r.telegram_id = u.telegram_id AND r.sent = FALSE AND r.remind_at <= NOW())
                  )
                """
            )

        sent_count = 0
        for row in candidate_rows:
            telegram_id = row["telegram_id"]
            try:
                saved_jobs = await get_saved_jobs(telegram_id)
                followups  = await get_due_followups(telegram_id)

                if not saved_jobs and not followups:
                    continue

                lines = ["👋 *Hey\\! Here's your evening checklist:*\n"]

                # ── Section 1: Jobs to apply ─────────────────────────────
                if saved_jobs:
                    lines.append("\n🔥 *Jobs to apply for:*")
                    for i, job in enumerate(saved_jobs[:10], 1):
                        title   = escape_md(job.get("title",   "Unknown"))
                        company = escape_md(job.get("company", "Unknown"))
                        lines.append(f"{i}\\. *{title}* \\({company}\\)")

                # ── Section 2: Follow-ups due ────────────────────────────
                if followups:
                    lines.append("\n⏰ *Follow\\-ups due today:*")
                    for f in followups:
                        title   = escape_md(f.get("title",   "Unknown"))
                        company = escape_md(job.get("company", "Unknown"))
                        lines.append(f"• *{title}* \\({company}\\)")
                    lines.append("_Consider sending a quick follow\\-up email to stand out\\!_")

                lines.append("\n_Tap a job to view or remove it\\._")
                msg = "\n".join(lines)

                # Use saved_jobs_keyboard so each job has a view + delete button
                kb = saved_jobs_keyboard(saved_jobs) if saved_jobs else InlineKeyboardMarkup([
                    [InlineKeyboardButton("📋 Open Tracker", callback_data="tracker")]
                ])

                from utils.safe_send import safe_send_message
                wb_id = u.get("bot_id", 1)
                wt_app = get_app_for_bot_id(wb_id) or _bot_app

                await safe_send_message(
                    bot=wt_app.bot,
                    chat_id=telegram_id,
                    text=msg,
                    reply_markup=kb,
                    parse_mode="MarkdownV2",
                    bot_id=wb_id
                )

                # Mark those follow-up reminders as sent
                if followups:
                    await mark_reminders_sent([f["id"] for f in followups])

                sent_count += 1
            except Exception as e:
                logger.error(f"Failed to send evening digest to {telegram_id}: {e}")

        logger.info(f"🌆 Evening digest sent to {sent_count} users")

    except Exception as e:
        logger.error(f"❌ Evening digest failed: {e}")
        if _bot_app:
            try:
                await send_error_alert(_bot_app.bot, "Scheduler — _send_evening_digest", e)
            except Exception:
                pass


async def _run_career_sync_job():
    """Background scheduled job: sync all active career page sources (Production only)."""
    from config import settings
    if settings.ENVIRONMENT != "production":
        logger.info("ℹ️ Career sync job skipped (ENVIRONMENT is not production).")
        return

    try:
        from services.career_sync import run_career_sync
        await run_career_sync()
    except Exception as e:
        logger.error(f"❌ Career sync job failed: {e}")
        if _bot_app:
            try:
                await send_error_alert(_bot_app.bot, "Scheduler — _run_career_sync_job", e)
            except Exception:
                pass


async def _send_morning_linkedin_post_job():
    """Background scheduled job: send 8:00 AM IST LinkedIn post draft to Admin."""
    try:
        from services.linkedin_post_generator import send_scheduled_linkedin_post
        if _bot_app:
            await send_scheduled_linkedin_post(_bot_app.bot, slot="morning")
    except Exception as e:
        logger.error(f"❌ Morning LinkedIn post generator failed: {e}")


async def _send_evening_linkedin_post_job():
    """Background scheduled job: send 5:00 PM IST LinkedIn post draft to Admin."""
    try:
        from services.linkedin_post_generator import send_scheduled_linkedin_post
        if _bot_app:
            await send_scheduled_linkedin_post(_bot_app.bot, slot="evening")
    except Exception as e:
        logger.error(f"❌ Evening LinkedIn post generator failed: {e}")


async def _sync_command_sheet_24h_job():
    """Background scheduled job: refresh Live_Jobs & Founder_Memory in Froncy_Command_Sheet every 24h."""
    try:
        from services.sheets_sync import sync_command_sheet_24h
        await sync_command_sheet_24h()
    except Exception as e:
        logger.warning(f"⚠️ 24h Command Sheet sync failed: {e}")


from datetime import datetime
from zoneinfo import ZoneInfo

def start_scheduler():
    """Start all scheduled jobs."""
    # Daily alerts — every 10 min
    scheduler.add_job(
        _send_daily_alerts,
        CronTrigger(minute="*/10"),
        id="daily_alerts",
        name="Send daily job alerts every 10 min",
        replace_existing=True,
    )

    # Evening Digest — 13:00 UTC = 6:30 PM IST
    scheduler.add_job(
        _send_evening_digest,
        CronTrigger(hour=13, minute=0),
        id="evening_digest",
        name="Evening digest at 6:30 PM IST",
        replace_existing=True,
    )

    # Friday Scorecard — Fridays at 13:00 UTC = 6:30 PM IST
    scheduler.add_job(
        _send_weekly_digest,
        CronTrigger(day_of_week='fri', hour=13, minute=0),
        id="weekly_digest",
        name="Friday scorecard at 6:30 PM IST",
        replace_existing=True,
    )

    # Cleanup old manual jobs — Runs every day at midnight UTC
    scheduler.add_job(
        _cleanup_old_manual_jobs,
        CronTrigger(hour=0, minute=0),
        id="cleanup_manual_jobs",
        name=f"Deactivate manual jobs older than {settings.JOB_RETENTION_DAYS} days",
        replace_existing=True,
    )

    # Downgrade expired trials — Runs every day at 00:05 UTC
    scheduler.add_job(
        _downgrade_expired_trials_job,
        CronTrigger(hour=0, minute=5),
        id="downgrade_expired_trials",
        name="Downgrade expired trials to free plan",
        replace_existing=True,
    )

    # Career Page Sync (Froncy V2) — every 60 minutes (Production only)
    if settings.ENVIRONMENT == "production":
        scheduler.add_job(
            _run_career_sync_job,
            CronTrigger(minute="0"),
            id="career_page_sync",
            name="Sync career pages every 60 min",
            max_instances=1,
            coalesce=True,
            replace_existing=True,
        )
    else:
        logger.info("ℹ️ Career page sync scheduler omitted (ENVIRONMENT is not production).")

    ist = ZoneInfo("Asia/Kolkata")

    # LinkedIn Viral Post Delivery (Morning) — 8:00 AM IST daily (for 9:00 AM post)
    scheduler.add_job(
        _send_morning_linkedin_post_job,
        CronTrigger(hour=8, minute=0, timezone=ist),
        id="linkedin_post_morning",
        name="Generate morning LinkedIn post at 8:00 AM IST",
        replace_existing=True,
    )

    # LinkedIn Viral Post Delivery (Evening) — 5:00 PM IST daily (for 6:00 PM post)
    scheduler.add_job(
        _send_evening_linkedin_post_job,
        CronTrigger(hour=17, minute=0, timezone=ist),
        id="linkedin_post_evening",
        name="Generate evening LinkedIn post at 5:00 PM IST",
        replace_existing=True,
    )

    # Shared Brain / Command Sheet 24h Sync — 7:30 AM IST daily (Production only)
    from services.sheets_sync import is_sheets_sync_configured
    logger.info(
        f"[SheetsSync] configured={is_sheets_sync_configured()} "
        f"sheet_id_set={bool((settings.COMMAND_SHEET_ID or '').strip())} "
        f"sa_json_set={bool((settings.GOOGLE_SERVICE_ACCOUNT_JSON or '').strip())}"
    )
    if settings.ENVIRONMENT == "production":
        scheduler.add_job(
            _sync_command_sheet_24h_job,
            CronTrigger(hour=7, minute=30, timezone=ist),
            id="command_sheet_sync_24h",
            name="Sync Live_Jobs and Founder_Memory to Google Sheet at 7:30 AM IST",
            max_instances=1,
            coalesce=True,
            replace_existing=True,
        )

    scheduler.start()
    logger.info("📅 Scheduler started")

    # Run initial cleanup of old jobs (15-day pruning) on boot
    asyncio.create_task(_cleanup_old_manual_jobs())


def stop_scheduler():
    """Stop the scheduler gracefully."""
    if scheduler.running:
        scheduler.shutdown(wait=False)
        logger.info("📅 Scheduler stopped")
