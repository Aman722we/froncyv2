"""
Jobs handlers — view jobs list, job details, and save/unsave jobs.
"""
from telegram import Update, InlineKeyboardMarkup, InlineKeyboardButton
from telegram.ext import ContextTypes
from loguru import logger
import asyncio

from db.users import get_user, increment_jobs_seen
from db.jobs import get_job_by_id, save_job, unsave_job, save_manual_job, unsave_manual_job
from db.manual_jobs import get_manual_jobs, get_manual_job_by_id, count_manual_jobs, get_personalized_manual_jobs
from db.connection import get_pool
from services.reset_service import check_and_reset_daily
from utils.limits import get_limit
from utils import keyboards, messages
from utils.helpers import get_effective_plan


async def daily_feed_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Handle /daily_feed command or 'menu_daily' callback."""
    user_id = update.effective_user.id
    
    from db.manual_jobs import (
        get_personalized_manual_jobs,
        get_seen_jobs,
        count_manual_jobs,
        log_jobs_sent,
        count_new_jobs_since,
        get_daily_feed_snapshot,
        save_daily_feed_snapshot,
    )
    
    # Fire all independent queries in parallel
    bot_id = context.bot_data.get('bot_id', 1)
    user, seen_jobs, total_active_jobs = await asyncio.gather(
        get_user(user_id, bot_id=bot_id),
        get_seen_jobs(user_id, bot_id=bot_id),
        count_manual_jobs(),
    )
    
    if not user or not user.get("is_onboarded"):
        msg = "⚠️ Please finish your setup first! Type /start to complete your profile."
        if update.callback_query:
            await update.callback_query.answer()
            await update.callback_query.edit_message_text(msg)
        else:
            await update.message.reply_text(msg)
        return

    if update.callback_query:
        await update.callback_query.answer()

    plan = get_effective_plan(user)
    
    user_dict = {
        "telegram_id": user_id,
        "bot_id": bot_id,
        "skills": user.get("skills", []),
        "location_pref": user.get("location_pref", "remote"),
        "plan": plan,
        "experience_level": user.get("experience_level", "0"),
        "batch_year": user.get("batch_year"),
        "role_pref": user.get("role_pref", "fullstack"),
    }
    
    feed_limit = 8 if plan in ("pro", "proplus", "premium", "trial") else 5

    from datetime import datetime, timedelta, timezone
    from config import settings
    from db.company_prefs import get_user_company_prefs
    from utils.visibility import is_job_visible_to_user

    async def _fetch_applied_ids() -> set[int]:
        try:
            pool = get_pool()
            async with pool.acquire() as conn:
                rows = await conn.fetch(
                    "SELECT job_id FROM applications WHERE telegram_id = $1 AND is_manual = TRUE",
                    user_id,
                )
                return {r["job_id"] for r in rows}
        except Exception as e:
            logger.warning(f"Could not fetch applied jobs for daily feed badge: {e}")
            return set()

    use_gates = getattr(settings, "DIGEST_QUALITY_GATES", False)
    (u_mutes, u_follows), snapshot_jobs, applied_job_ids = await asyncio.gather(
        get_user_company_prefs(user_id, is_pro=(plan in ("pro", "trial", "proplus", "premium"))),
        get_daily_feed_snapshot(user_id, bot_id=bot_id),
        _fetch_applied_ids(),
    )

    replayed_from_snapshot = False
    jobs: list[dict] = []
    if snapshot_jobs:
        vis_ctx = "digest" if use_gates else "browse"
        jobs = [
            j for j in snapshot_jobs
            if is_job_visible_to_user(user_dict, j, u_mutes, u_follows, context=vis_ctx)
        ][:feed_limit]
        if jobs:
            replayed_from_snapshot = True
            if use_gates:
                from services.scheduler import _compute_matched_new_24h
                new_jobs = _compute_matched_new_24h(jobs, datetime.now(timezone.utc))
            else:
                new_jobs = await count_new_jobs_since(datetime.now(timezone.utc) - timedelta(hours=24))

    if not replayed_from_snapshot:
        if use_gates:
            from db.manual_jobs import get_digest_candidates
            from services.scheduler import _compute_matched_new_24h
            res = await get_digest_candidates(
                user_dict,
                seen_job_ids=seen_jobs,
                exclude_sent_within_days=3,
                user_follows=u_follows,
                bot_id=bot_id,
            )
            jobs = [j for j in res["jobs"] if is_job_visible_to_user(user_dict, j, u_mutes, u_follows, context="digest")][:feed_limit]
            new_jobs = _compute_matched_new_24h(jobs, datetime.now(timezone.utc))
        else:
            # Fetch jobs + freshness count in parallel (legacy)
            jobs, new_jobs = await asyncio.gather(
                get_personalized_manual_jobs(
                    user_dict,
                    seen_job_ids=seen_jobs,
                    limit=feed_limit,
                    exclude_sent_within_days=3,
                    max_age_days=10,
                    bot_id=bot_id,
                ),
                count_new_jobs_since(datetime.now(timezone.utc) - timedelta(hours=24)),
            )
            if jobs:
                jobs = [j for j in jobs if is_job_visible_to_user(user_dict, j, u_mutes, u_follows, context="browse")]

    # Build optional skill tip (Phase 4) — compute from last 20 matched jobs
    skill_tip = None
    try:
        from db.manual_jobs import get_manual_jobs
        from utils.messages import compute_manual_job_match
        import random
        # Only show the tip ~30% of the time to avoid repetition
        if random.random() < 0.30:
            sample_jobs = await get_manual_jobs(limit=20)
            missing_skills: dict[str, int] = {}
            user_skills_lower = {s.lower() for s in (user_dict.get("skills") or [])}
            for job in sample_jobs:
                job_skills = [s.lower() for s in (job.get("skills") or [])]
                for sk in job_skills:
                    if sk not in user_skills_lower:
                        missing_skills[sk] = missing_skills.get(sk, 0) + 1
            if missing_skills:
                top_skill, count = max(missing_skills.items(), key=lambda x: x[1])
                pct = round((count / len(sample_jobs)) * 100)
                if pct >= 30:  # only show if meaningful
                    skill_tip = f"{pct}% of your matched jobs require {top_skill.title()}. Adding it could unlock more matches!"
    except Exception:
        skill_tip = None  # non-critical, never crash the feed

    if not jobs:
        msg = messages.no_jobs_found()
        if use_gates:
            from db.users import consume_zero_digest_hint
            if await consume_zero_digest_hint(user_id, bot_id):
                msg += "\n\n💡 _Few matches this week\\. Widen your skills in My Profile or browse all jobs\\._"
        kb = InlineKeyboardMarkup([
            [InlineKeyboardButton("🔍 Browse Jobs", callback_data="menu_jobs")],
            [InlineKeyboardButton("🔙 Back to Menu", callback_data="back_menu")],
        ])
    else:
        pro_delivered = 0
        pro_sent_map = {}
        if plan == "free":
            from db.tracker import count_pro_delivered_jobs, get_pro_earliest_sent_map
            jids = [j["id"] for j in jobs]
            pro_delivered, pro_sent_map = await asyncio.gather(
                count_pro_delivered_jobs(jids),
                get_pro_earliest_sent_map(jids),
            )
        msg = messages.format_daily_feed_message(
            jobs,
            plan,
            total_active_jobs,
            user=user_dict,
            new_jobs=new_jobs,
            skill_tip=skill_tip,
            pro_delivered_count=pro_delivered,
            applied_job_ids=applied_job_ids,
            viewed_job_ids=set(seen_jobs or []),
            pro_sent_map=pro_sent_map,
        )
        kb = keyboards.daily_feed_keyboard(jobs, plan)

    if update.callback_query:
        await update.callback_query.edit_message_text(msg, reply_markup=kb, parse_mode="MarkdownV2", disable_web_page_preview=True)
    else:
        await update.message.reply_text(msg, reply_markup=kb, parse_mode="MarkdownV2", disable_web_page_preview=True)

    if jobs and not replayed_from_snapshot:
        job_ids = [j["id"] for j in jobs]
        await save_daily_feed_snapshot(user_id, job_ids, bot_id=bot_id, overwrite=True)
        await log_jobs_sent(user_id, job_ids, bot_id=bot_id, source="feed")


async def view_jobs(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Handle /jobs command and 'View Jobs' / pagination buttons."""
    user_id = update.effective_user.id
    await check_and_reset_daily(user_id, get_pool())
    bot_id = context.bot_data.get('bot_id', 1)
    user = await get_user(user_id, bot_id=bot_id)

    if not user or not user.get("is_onboarded"):
        msg = "⚠️ Please finish your setup first! Type /start to complete your profile."
        if update.callback_query:
            await update.callback_query.answer()
            await update.callback_query.edit_message_text(msg)
        else:
            await update.message.reply_text(msg)
        return

    plan = get_effective_plan(user)
    
    # Determine page number
    page = 1
    if update.callback_query and update.callback_query.data.startswith("jobs_page_"):
        page = int(update.callback_query.data.split("_")[-1])

    jobs_seen_today = user.get("jobs_seen_today", 0)
    offset = (page - 1) * 5
    display_count = 5

    from db.manual_jobs import get_personalized_manual_jobs, get_seen_jobs, count_manual_jobs
    
    # Get active filters
    filters = context.user_data.get("job_filters", {})
    
    user_dict = {
        "telegram_id": user.get("telegram_id"),
        "bot_id": bot_id,
        "skills": user.get("skills") or [],
        "location_pref": user.get("location_pref") or "remote",
        "plan": plan,
        "experience_level": user.get("experience_level") or "0",
        "batch_year": user.get("batch_year"),
        "role_pref": user.get("role_pref") or "fullstack",
    }
    import asyncio
    
    # Run independent DB queries concurrently to slash network latency
    total_active_jobs = await count_manual_jobs()
    
    f_stream = filters.get("stream", "mine")
    ignore_role = True if f_stream == "all" else False
    
    from db.company_prefs import get_user_company_prefs
    from utils.visibility import is_job_visible_to_user
    from utils.geo_classifier import matches_user_location_pref
    from config import settings

    raw_flag = bool(getattr(settings, "BROWSE_SOFT_RANKING", False))
    test_users_raw = str(getattr(settings, "BROWSE_SOFT_RANKING_TEST_USERS", "") or "")
    test_user_ids = {int(x.strip()) for x in test_users_raw.split(",") if x.strip().isdigit()}
    use_browse_soft = raw_flag or (user_id in test_user_ids)
    retention_days = int(getattr(settings, "JOB_RETENTION_DAYS", 14))
    filter_sig = "|".join(f"{k}={filters.get(k, '')}" for k in ("stream", "exp", "loc", "time", "match"))

    if plan == "free":
        # Free users: latest/top jobs capped by browse_max limit (up to 2 pages of 5)
        free_browse_limit = get_limit("free", "browse_max") or 10
        pro_browse_limit = get_limit("pro", "browse_max") or 200
        max_free_pages = max(1, free_browse_limit // 5)
        if page > max_free_pages:
            from services.pricing_service import get_current_pricing
            price_suffix = ""
            try:
                p = await get_current_pricing(get_pool())
                if p and p.get("current_price"):
                    price_suffix = f" (₹{int(p['current_price'])}/mo)"
            except Exception:
                pass
            msg = (
                f"🔒 *Free Browse shows the latest {free_browse_limit} roles*\n\n"
                f"Upgrade to Pro to browse up to {pro_browse_limit} filtered roles with full match scores and skill\\-gap insights\\."
            )
            kb = keyboards.InlineKeyboardMarkup([
                [keyboards.InlineKeyboardButton(f"⚡ Unlock Full Browse{price_suffix}", callback_data="upgrade_pro")],
                [keyboards.InlineKeyboardButton("🔙 Back to Menu", callback_data="back_menu")]
            ])
            if update.callback_query:
                await update.callback_query.answer()
                await update.callback_query.edit_message_text(msg, reply_markup=kb, parse_mode="MarkdownV2")
            else:
                await update.message.reply_text(msg, reply_markup=kb, parse_mode="MarkdownV2")
            return
        if use_browse_soft:
            from db.manual_jobs import get_browse_candidates
            u_mutes, u_follows = await get_user_company_prefs(user_id, is_pro=False)
            eligible_jobs = await get_browse_candidates(
                user_dict,
                max_age_days=retention_days,
                pool_limit=600,
                ignore_role_filter=ignore_role,
                include_different_stream=False,
                filter_key=filter_sig,
                user_mutes=u_mutes,
                user_follows=u_follows,
            )
            filtered_jobs = eligible_jobs[:10]
            total_active_jobs = len(eligible_jobs)
        else:
            raw_jobs, (u_mutes, u_follows) = await asyncio.gather(
                get_manual_jobs(limit=50, offset=0),
                get_user_company_prefs(user_id, is_pro=False),
            )
            filtered_jobs = [
                j for j in raw_jobs
                if is_job_visible_to_user(user_dict, j, u_mutes, u_follows, context="browse")
                and matches_user_location_pref(user_dict.get("location_pref"), j)
            ][:10]
    else:
        # Pro / Trial: personalized, browse across full fresh pool (up to retention window)
        if use_browse_soft:
            from db.manual_jobs import get_browse_candidates
            u_mutes, u_follows = await get_user_company_prefs(user_id, is_pro=True)
            all_jobs = await get_browse_candidates(
                user_dict,
                max_age_days=retention_days,
                pool_limit=600,
                ignore_role_filter=ignore_role,
                include_different_stream=ignore_role,
                filter_key=filter_sig,
                user_mutes=u_mutes,
                user_follows=u_follows,
            )
        else:
            (u_mutes, u_follows), candidate_jobs = await asyncio.gather(
                get_user_company_prefs(user_id, is_pro=True),
                get_personalized_manual_jobs(
                    user_dict,
                    limit=200,
                    max_age_days=retention_days,
                    ignore_role_filter=ignore_role,
                    bot_id=bot_id,
                ),
            )
            all_jobs = [
                j for j in candidate_jobs
                if is_job_visible_to_user(user_dict, j, u_mutes, u_follows, context="browse")
                and matches_user_location_pref(user_dict.get("location_pref"), j)
            ]
        # Apply filters for Pro/Trial
        filtered_jobs = []
        f_exp = filters.get("exp", "any")
        f_time = filters.get("time", "any")
        f_match = filters.get("match", "any")
        f_loc = filters.get("loc", "any")
        
        from datetime import datetime, timezone
        now = datetime.now(timezone.utc)
        
        for job in all_jobs:
            # 1. Experience Filter
            job_exp = job.get("min_yoe", 0)
            if f_exp != "any":
                if f_exp == "0" and job_exp > 0: continue
                elif f_exp == "1" and job_exp != 1: continue
                elif f_exp == "2" and job_exp != 2: continue
                elif f_exp == "3" and job_exp < 3: continue
                
            # 2. Location Filter
            if f_loc != "any":
                job_loc = (job.get("location") or "remote").lower()
                if f_loc == "remote" and "remote" not in job_loc: continue
                if f_loc == "onsite" and "remote" in job_loc: continue

            # 3. Recency Filter
            if f_time != "any":
                posted = job.get("posted_at")
                if posted:
                    if isinstance(posted, str):
                        dt = datetime.fromisoformat(posted.replace('Z', '+00:00'))
                    else:
                        dt = posted
                    diff_hours = (now - dt).total_seconds() / 3600
                    if f_time == "1d" and diff_hours > 24: continue
                    elif f_time == "3d" and diff_hours > 72: continue
                    
            # 4. Match Level Filter
            if f_match != "any":
                score = job.get("_match_score", 0)
                if f_match == "high" and score < 70: continue
                elif f_match == "med" and score < 40: continue

            filtered_jobs.append(job)

    # Fetch applied job IDs to show ✅ Applied badge (DO NOT filter out — let all jobs show)
    from db.connection import get_pool as _get_pool_jobs
    applied_job_ids = set()
    try:
        pool = _get_pool_jobs()
        async with pool.acquire() as conn:
            rows = await conn.fetch(
                "SELECT job_id FROM applications WHERE telegram_id = $1 AND is_manual = TRUE",
                user_id
            )
            applied_job_ids = {r["job_id"] for r in rows}
    except Exception as e:
        logger.warning(f"Could not fetch applied jobs for badge: {e}")
        
    total_filtered = len(filtered_jobs)
    if use_browse_soft and plan != "free":
        total_active_jobs = total_filtered
    page_jobs = filtered_jobs[offset:offset+display_count]

    force_new = context.user_data.pop("force_new_message", False)
    
    if not page_jobs:
        if page > 1: msg = messages.no_jobs_found()
        else: msg = messages.no_jobs_found()
        back_kb = keyboards.InlineKeyboardMarkup([[
            keyboards.InlineKeyboardButton("🔙 Back to Menu", callback_data="back_menu"),
            keyboards.InlineKeyboardButton("⚙️ Filters", callback_data="jobs_filter_menu")
        ]])
        if update.callback_query and not force_new:
            await update.callback_query.answer()
            await update.callback_query.edit_message_text(msg, reply_markup=back_kb, parse_mode="MarkdownV2")
        else:
            if update.callback_query:
                await update.callback_query.answer()
                await context.bot.send_message(chat_id=update.callback_query.message.chat_id, text=msg, reply_markup=back_kb, parse_mode="MarkdownV2")
            else:
                await update.message.reply_text(msg, reply_markup=back_kb, parse_mode="MarkdownV2")
        return

    msg = messages.format_job_list_message(
        page_jobs,
        plan,
        total_filtered,
        user=user,
        applied_job_ids=applied_job_ids,
        page=page,
        total_active=total_active_jobs,
    )
    kb = keyboards.job_list_keyboard(
        page_jobs,
        plan,
        total_filtered,
        page=page,
        total_active=total_active_jobs,
    )


    if update.callback_query and not force_new:
        await update.callback_query.answer()
        await update.callback_query.edit_message_text(msg, reply_markup=kb, parse_mode="MarkdownV2", disable_web_page_preview=True)
    else:
        if update.callback_query:
            await update.callback_query.answer()
            await context.bot.send_message(chat_id=update.callback_query.message.chat_id, text=msg, reply_markup=kb, parse_mode="MarkdownV2", disable_web_page_preview=True)
        else:
            await update.message.reply_text(msg, reply_markup=kb, parse_mode="MarkdownV2", disable_web_page_preview=True)

    # Only increment counter on first view of the day (not on re-views)
    if jobs_seen_today == 0 and page == 1:
        await increment_jobs_seen(user_id, len(page_jobs))


async def view_job_detail(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Show details for a specific job."""
    query = update.callback_query
    await query.answer()

    data_parts = query.data.split("_")
    
    from_saved = False
    from_daily = False
    from_onb = False
    if data_parts[-1] == "saved":
        from_saved = True
        job_id = int(data_parts[-2])
    elif data_parts[-1] == "daily":
        from_daily = True
        job_id = int(data_parts[-2])
    elif data_parts[-1] == "onb":
        from_onb = True
        job_id = int(data_parts[-2])
    else:
        job_id = int(data_parts[-1])
        
    is_manual = "manual" in query.data

    if is_manual:
        job = await get_manual_job_by_id(job_id)
    else:
        job = await get_job_by_id(job_id)

    if not job or (from_onb and not job.get("is_active", True)):
        back_btn = InlineKeyboardButton(
            "💼 Browse Daily Feed" if from_onb else "🔙 Back to Jobs",
            callback_data="menu_daily" if from_onb else "menu_jobs",
        )
        await query.edit_message_text(
            messages.error_job_not_found(),
            reply_markup=keyboards.InlineKeyboardMarkup([[back_btn]]),
            parse_mode="MarkdownV2"
        )
        return

    user_id = update.effective_user.id
    bot_id = context.bot_data.get('bot_id', 1)
    
    user = await get_user(user_id, bot_id=bot_id)
    if not user or not user.get("is_onboarded"):
        msg = "⚠️ Please finish your setup first! Type /start to complete your profile."
        if query:
            try:
                await query.answer(msg, show_alert=True)
            except Exception:
                pass
            try:
                await query.edit_message_text(msg)
            except Exception:
                pass
        elif update.message:
            await update.message.reply_text(msg)
        return

    # User actually clicked to view the job, so mark it permanently seen
    from db.manual_jobs import mark_jobs_seen
    await mark_jobs_seen(user_id, [job_id], bot_id=bot_id)
    if from_onb:
        logger.info(
            f"[OnbPreviewClick] user={user_id} bot={bot_id} action=view source=onb_preview job_id={job_id}"
        )
    plan = get_effective_plan(user)
    user_skills = user.get("skills", [])
    user_exp = user.get("experience_level", "0")

    if job.get("is_manual"):
        from utils.messages import compute_manual_job_match
        details = compute_manual_job_match(user, job)
    else:
        from utils.messages import compute_match_details
        details = compute_match_details(user_skills, job.get("skills", []), str(user_exp), job.get("experience_required"))
    score = details["score"]
    
    from db.company_prefs import get_user_company_prefs
    from utils.visibility import is_job_visible_to_user
    u_mutes, u_follows = await get_user_company_prefs(user_id, is_pro=(plan in ("pro", "trial", "proplus", "premium")))
    if not is_job_visible_to_user(user, job, u_mutes, u_follows, context="browse"):
        await query.answer("⚠️ This job is from a company you muted.", show_alert=True)
        return

    from db.manual_requests import get_completed_request_reply, is_request_completed
    hr_reply = None
    hr_completed = False
    if is_manual:
        hr_reply = await get_completed_request_reply(user_id, "HR_CONTACT", job_id)
        hr_completed = await is_request_completed(user_id, "HR_CONTACT", job_id)

    msg = messages.job_detail_message(job, plan=plan, user=user, hr_reply=hr_reply)

    # Check Apply Smart usage to decide whether to show lock icon on the button
    from db.users import get_apply_smart_usage
    from db.connection import get_pool as _get_pool_detail
    _as_usage = await get_apply_smart_usage(user_id)
    _as_limit = {"free": 1, "trial": 5, "pro": 10}.get(plan, 1)
    _as_locked = _as_usage.get("used", 0) >= _as_limit

    # Check if user has already applied to this job
    _is_applied = False
    try:
        pool = _get_pool_detail()
        async with pool.acquire() as conn:
            _is_applied = bool(await conn.fetchval(
                "SELECT 1 FROM applications WHERE telegram_id = $1 AND job_id = $2 AND is_manual = TRUE",
                user_id, job_id
            ))
    except Exception:
        pass

    kb = keyboards.job_detail_keyboard(job, plan=plan, score=score, from_saved=from_saved, from_daily=from_daily, from_onb=from_onb, user_id=user_id, apply_smart_locked=_as_locked, is_applied=_is_applied, hr_granted=hr_completed)

    is_revisit = query.data.startswith("revisit_")

    if (query.message and query.message.document) or is_revisit:
        await query.edit_message_reply_markup(reply_markup=None)
        await context.bot.send_message(
            chat_id=user_id,
            text=msg,
            reply_markup=kb,
            parse_mode="MarkdownV2",
            disable_web_page_preview=True
        )
    else:
        await query.edit_message_text(msg, reply_markup=kb, parse_mode="MarkdownV2", disable_web_page_preview=True)


async def save_job_callback(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Handle saving a job."""
    query = update.callback_query
    user_id = update.effective_user.id
    job_id = int(query.data.split("_")[-1])

    saved = await save_job(user_id, job_id)
    if saved:
        await query.answer("✅ Job saved!")
    else:
        await query.answer("ℹ️ Job already saved.")


async def unsave_job_callback(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Handle unsaving a job (from saved jobs list)."""
    query = update.callback_query
    user_id = update.effective_user.id
    job_id = int(query.data.split("_")[-1])

    await unsave_job(user_id, job_id)
    await query.answer("🗑 Job removed from saved list.")

    # Refresh saved jobs list after deletion
    from handlers.settings import view_saved_jobs
    await view_saved_jobs(update, context)


async def unsave_manual_job_callback(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Handle unsaving a manual job (from saved jobs list)."""
    query = update.callback_query
    user_id = update.effective_user.id
    manual_job_id = int(query.data.split("_")[-1])

    await unsave_manual_job(user_id, manual_job_id)
    await query.answer("🗑 Job removed from saved list.")

    # Refresh saved jobs list after deletion
    from handlers.settings import view_saved_jobs
    await view_saved_jobs(update, context)


async def save_manual_job_callback(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Handle saving a manual (admin-curated) job."""
    query = update.callback_query
    user_id = update.effective_user.id
    manual_job_id = int(query.data.split("_")[-1])

    saved = await save_manual_job(user_id, manual_job_id)
    if saved:
        await query.answer("✅ Job saved!")
    else:
        await query.answer("ℹ️ Job already saved.")


async def jobs_filter_menu(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Show the job filter menu."""
    query = update.callback_query
    await query.answer()
    
    filters = context.user_data.get("job_filters", {})
    from utils import keyboards
    from utils import messages
    kb = keyboards.filter_menu_keyboard(filters)
    
    msg = "⚙️ *Filter Jobs*\nSelect your preferences below:"
    await query.edit_message_text(messages.escape_md(msg), reply_markup=kb, parse_mode="MarkdownV2")


async def handle_filter_toggle(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Toggle a specific filter and refresh the menu."""
    query = update.callback_query
    await query.answer()
    
    data = query.data
    filters = context.user_data.get("job_filters", {})
    
    if data == "filter_clear":
        context.user_data["job_filters"] = {}
    elif data.startswith("filter_"):
        parts = data.split("_")
        if len(parts) >= 3:
            category = parts[1]
            val = "_".join(parts[2:])
            filters[category] = val
            context.user_data["job_filters"] = filters
            
    # Refresh menu
    from utils import keyboards
    from utils import messages
    kb = keyboards.filter_menu_keyboard(context.user_data.get("job_filters", {}))
    msg = "⚙️ *Filter Jobs*\nSelect your preferences below:"
    try:
        await query.edit_message_text(messages.escape_md(msg), reply_markup=kb, parse_mode="MarkdownV2")
    except Exception:
        pass # message not modified


async def remind_me_callback(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Handle ⏳ Remind Me for a regular (scraped) job.
    Saves the job and confirms with a toast. The scheduler will nudge the user at 6:30 PM."""
    query = update.callback_query
    user_id = update.effective_user.id
    # callback_data format: remind_job_<job_id>
    job_id = int(query.data.split("_")[-1])

    saved = await save_job(user_id, job_id)
    if saved:
        await query.answer("⏳ Saved! I'll remind you to apply at 6:30 PM.", show_alert=True)
    else:
        await query.answer("ℹ️ Already in your saved list. I'll remind you at 6:30 PM.", show_alert=True)


async def remind_me_manual_callback(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Handle ⏳ Remind Me for a manual (admin-curated) job.
    Saves the job and confirms with a toast. The scheduler will nudge the user at 6:30 PM."""
    query = update.callback_query
    user_id = update.effective_user.id
    # callback_data format: remind_manual_<job_id>
    job_id = int(query.data.split("_")[-1])

    saved = await save_manual_job(user_id, job_id)
    if saved:
        await query.answer("⏳ Saved! I'll remind you to apply at 6:30 PM.", show_alert=True)
    else:
        await query.answer("ℹ️ Already in your saved list. I'll remind you at 6:30 PM.", show_alert=True)


# ─────────────────────────────────────────────────────────
# Apply Smart — One-Click Application Kit
# ─────────────────────────────────────────────────────────

# Daily limits per plan
APPLY_SMART_LIMITS = {
    "free": 1,
    "trial": 5,
    "pro": 10,
}


async def apply_smart_callback(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Handle 🚀 Apply Smart button — sunset notice."""
    query = update.callback_query
    if query:
        bot_name = (context.bot.first_name or "Froncy") if context and context.bot else "Froncy"
        await query.answer(f"Apply Smart is no longer available in {bot_name}.", show_alert=False)
    return

    if False:
        pass

    # ── 2. Check daily limit ─────────────────────────────────────────────────
    from db.users import get_apply_smart_usage, increment_apply_smart_used
    usage = await get_apply_smart_usage(user_id)
    limit = APPLY_SMART_LIMITS.get(plan, 1)
    used = usage.get("used", 0)

    if used >= limit:
        # Show the full upgrade page (just like ATS/filter limits do)
        from services.pricing_service import get_current_pricing
        from db.connection import get_pool as _get_pool_pricing
        from utils.messages import upgrade_early_adopter_message, upgrade_regular_message
        pricing = await get_current_pricing(_get_pool_pricing())
        if pricing.get("is_early_adopter_active"):
            upgrade_msg = upgrade_early_adopter_message(pricing, bot_name=context.bot.first_name)
        else:
            upgrade_msg = upgrade_regular_message(pricing, bot_name=context.bot.first_name)

        if plan in ("pro", "trial"):
            limit_text = (
                f"⚠️ *Apply Smart Daily Limit Reached*\n\n"
                f"You've used all {limit} Apply Smarts for today\\.\n"
                "Your limit resets at midnight\\! 🌙\n\n"
                "While you wait, explore more jobs or check your tracker\\."
            )
            kb = InlineKeyboardMarkup([
                [InlineKeyboardButton("🔍 Explore Jobs", callback_data="menu_jobs")],
                [InlineKeyboardButton("⬅️ Back", callback_data=f"manual_view_{job_id}")],
            ])
            await query.edit_message_text(limit_text, parse_mode="MarkdownV2", reply_markup=kb)
        else:
            kb = InlineKeyboardMarkup([
                [InlineKeyboardButton("💎 Upgrade Now", callback_data="upgrade_pro")],
                [InlineKeyboardButton("⬅️ Back to Job", callback_data=f"manual_view_{job_id}")],
            ])
            await query.edit_message_text(upgrade_msg, parse_mode="MarkdownV2", reply_markup=kb)
        return

    # ── 3. Fetch job + HM details ──────────────────────────────────────────────
    job = await get_manual_job_by_id(job_id)
    if not job:
        await query.answer("⚠️ Job not found.", show_alert=True)
        return

    hm_name = (job.get("hm_name") or "").strip()
    hm_role = (job.get("hm_role") or "").strip()
    hm_linkedin = (job.get("hm_linkedin") or "").strip()
    hm_email = (job.get("hm_email") or "").strip()
    has_linkedin = bool(hm_name and hm_linkedin)
    has_email = bool(hm_name and hm_email)

    # Build job description for the LLM
    job_desc = (
        f"Job Title: {job.get('title', '')}\n"
        f"Company: {job.get('company', '')}\n"
        f"Location: {job.get('location', '')}\n"
        f"Skills Required: {', '.join(job.get('skills', []))}\n"
        f"Experience: {job.get('min_yoe', 0)} years\n"
        f"Salary: {job.get('salary', 'Not disclosed')}\n"
    )

    # ── 4. Instantly respond — free the user to browse ────
    # ATS Resume is now a SEPARATE beta button — Apply Smart focuses on Cover Letter + Outreach
    pending_steps = ["⏳ Cover Letter"]
    if has_linkedin:
        pending_steps.append("⏳ LinkedIn Connection Note + DM")
    if has_email:
        pending_steps.append("⏳ Cold Email")
    pending_steps.append("⏳ Application Tracked \u002b Follow-up Reminder")

    from utils.helpers import escape_md

    def _build_loading_text(header: str, steps: list[str], company_esc: str) -> str:
        steps_text = "\n".join(f"  {s}" for s in steps)
        return (
            f"{escape_md(header)}\n\n"
            f"Building your kit for *{company_esc}*\\.\n"
            f"This will take at least \\~3 mins, so explore other jobs 🔔\n\n"
            f"*Progress:*\n{escape_md(steps_text)}"
        )

    explore_kb = InlineKeyboardMarkup([[
        InlineKeyboardButton("🔍 Explore Other Jobs", callback_data="explore_loading_jobs")
    ]])

    company_name = escape_md(job.get('company', 'this company'))

    loading_msg = await query.edit_message_text(
        _build_loading_text("🚀 Apply Smart Engine Starting!", pending_steps, company_name),
        parse_mode="MarkdownV2",
        reply_markup=explore_kb,
    )

    # Increment counter immediately (prevents double-clicks)
    await increment_apply_smart_used(user_id)

    # ── 5. Kick off background generation ─────────────────
    async def _generate_kit():
        step_states = {
            "cover_letter": "⏳",
            "outreach": "⏳" if (has_linkedin or has_email) else None,
            "tracking": "⏳",
        }

        async def _refresh_loading(current_action: str):
            lines = [f"{step_states['cover_letter']} Cover Letter"]
            if step_states["outreach"] is not None:
                if has_linkedin and has_email:
                    lines.append(f"{step_states['outreach']} LinkedIn Connection Note + DM + Cold Email")
                elif has_linkedin:
                    lines.append(f"{step_states['outreach']} LinkedIn Connection Note + DM")
                else:
                    lines.append(f"{step_states['outreach']} Cold Email")
            lines.append(f"{step_states['tracking']} Application Tracked + Follow-up Reminder")
            try:
                await loading_msg.edit_text(
                    _build_loading_text(current_action, lines, company_name),
                    parse_mode="MarkdownV2",
                    reply_markup=explore_kb,
                )
            except Exception as e:
                logger.warning(f"Apply Smart loading edit failed: {e}")

        try:
            from db.connection import get_pool as _get_pool
            from services.llm_service import (
                generate_cover_letter, generate_outreach_templates, LLMMode,
            )

            # Step 1: Cover Letter
            await _refresh_loading("⚙️ Step 1/3: Writing Cover Letter...")

            cover_letter = await generate_cover_letter(
                resume_text=resume_text,
                job_description=job_desc,
                mode=LLMMode.QUALITY,
            )
            step_states["cover_letter"] = "✅"

            # Step 2: Outreach (LinkedIn / Cold Email)
            outreach = {}
            if has_linkedin or has_email:
                await _refresh_loading("⚙️ Step 2/3: Drafting outreach messages...")
                outreach = await generate_outreach_templates(
                    resume_text=resume_text,
                    job_description=job_desc,
                    hm_name=hm_name or "Hiring Manager",
                    hm_role=hm_role or "Hiring Manager",
                    company=job.get("company", "the company"),
                    generate_linkedin=has_linkedin,
                    generate_email=has_email,
                )
                step_states["outreach"] = "✅"

            # Step 3: Sending the kit
            await _refresh_loading("⚙️ Step 3/3: Sending your kit...")
            await _refresh_loading("✅ All done! Your kit is below 👇")

            # ── Deliver Kit ─────────────────────────────────────────────────────
            company = job.get("company", "Company")
            company_esc = escape_md(company)

            import random as _random
            has_outreach = has_linkedin or has_email
            mins_saved = _random.randint(25, 35) if has_outreach else _random.randint(15, 20)
            await context.bot.send_message(
                chat_id=user_id,
                text=(
                    f"🎉 *Everything you need to apply is ready\\!*\n\n"
                    f"⚡ Estimated manual work saved: *{mins_saved} minutes*\n"
                    f"Here's your kit for *{company_esc}* 👇"
                ),
                parse_mode="MarkdownV2",
            )

            from db.tracker import log_ai_usage as _log_ai
            await _log_ai(user_id, "apply_smart")

            job_url_raw = job.get("url", "") or ""
            import re as _re
            _valid_url = bool(_re.match(r'^https?://[^\s/$.?#][^\s]*\.[^\s]{2,}', job_url_raw, _re.IGNORECASE))
            job_url = job_url_raw if _valid_url else ""
            job_url_esc = escape_md(job_url) if job_url else ""

            kit_parts = [
                f"✍️ *Cover Letter* \\(tap to copy\\):",
                f"```\n{cover_letter}\n```",
            ]
            if job_url:
                kit_parts += ["", f"🔗 *Apply here:* {job_url_esc}"]

            if outreach:
                hm_name_esc = escape_md(hm_name or "N/A")
                hm_role_esc = escape_md(hm_role or "N/A")
                kit_parts += [
                    "", "──────────────",
                    f"👤 *Hiring Manager:* {hm_name_esc} \\({hm_role_esc}\\)",
                ]
                if hm_linkedin:
                    kit_parts.append(f"🔗 LinkedIn: {escape_md(hm_linkedin)}")
                if hm_email:
                    kit_parts.append(f"📧 Email: {escape_md(hm_email)}")
                if outreach.get("connection_note"):
                    kit_parts += ["", f"📌 *Connection Note* \\(\\<200 chars\\) \\(tap to copy\\):", f"```\n{outreach['connection_note'][:200]}\n```"]
                if outreach.get("linkedin_dm"):
                    kit_parts += ["", f"💬 *LinkedIn DM* \\(tap to copy\\):", f"```\n{outreach['linkedin_dm']}\n```"]
                if outreach.get("cold_email"):
                    kit_parts += [
                        "",
                        "📧 *Cold Email* \\(tap to copy\\):",
                        f"```\n{outreach['cold_email']}\n```",
                    ]

            kit_parts += [
                "",
                "──────────────",
                f"✅ Application tracked\\!",
                f"⏰ Follow\\-up reminder set for 3 days from now\\.",
                "",
                f"Good luck\\! 🚀",
            ]

            # Navigation buttons — no LaTeX button since ATS is now a separate beta feature
            nav_kb_buttons = []
            if job_url:
                nav_kb_buttons.append([InlineKeyboardButton("🔗 Apply Link", url=job_url)])
            nav_kb_buttons.append([InlineKeyboardButton("🔙 Back to Job", callback_data=f"revisit_manual_{job_id}")])
            nav_kb = InlineKeyboardMarkup(nav_kb_buttons)

            kit_text = "\n".join(kit_parts)

            # Telegram max message length is 4096 chars; split only if needed
            MAX_LEN = 4096
            if len(kit_text) <= MAX_LEN:
                await context.bot.send_message(
                    chat_id=user_id,
                    text=kit_text,
                    parse_mode="MarkdownV2",
                    reply_markup=nav_kb,
                    disable_notification=True,
                )
            else:
                # Split: send cover letter first, then outreach
                cl_msg = (
                    "✍️ *Cover Letter* \\(tap to copy\\):\n"
                    f"```\n{cover_letter}\n```"
                )
                await context.bot.send_message(
                    chat_id=user_id,
                    text=cl_msg,
                    parse_mode="MarkdownV2",
                    disable_notification=True,
                )
                if outreach:
                    outreach_msg_parts = ["📨 *Outreach Templates*\n"]
                    if outreach.get("connection_note"):
                        outreach_msg_parts += [
                            "📌 *Connection Note* \\(tap to copy\\):",
                            f"```\n{outreach['connection_note'][:200]}\n```\n",
                        ]
                    if outreach.get("linkedin_dm"):
                        outreach_msg_parts += [
                            "💬 *LinkedIn DM* \\(tap to copy\\):",
                            f"```\n{outreach['linkedin_dm']}\n```\n",
                        ]
                    if outreach.get("cold_email"):
                        outreach_msg_parts += [
                            "📧 *Cold Email* \\(tap to copy\\):",
                            f"```\n{outreach['cold_email']}\n```\n",
                        ]
                    outreach_msg_parts += [
                        "──────────────",
                        f"✅ Application tracked\\! ⏰ Follow\\-up in 3 days\\. Good luck\\! 🚀",
                    ]
                    await context.bot.send_message(
                        chat_id=user_id,
                        text="\n".join(outreach_msg_parts),
                        parse_mode="MarkdownV2",
                        reply_markup=nav_kb,
                        disable_notification=True,
                    )

            # Track application + set reminder (AFTER successful delivery)
            await _refresh_loading("⚙️ Tracking application & setting reminder...")
            from datetime import datetime, timedelta, timezone as _tz
            pool = _get_pool()
            async with pool.acquire() as conn:
                app_id = await conn.fetchval(
                    "SELECT id FROM applications WHERE telegram_id = $1 AND job_id = $2 AND is_manual = TRUE",
                    user_id, job_id
                )
                if not app_id:
                    app_id = await conn.fetchval(
                        """
                        INSERT INTO applications (telegram_id, job_id, status, is_manual)
                        VALUES ($1, $2, 'tracked', TRUE)
                        RETURNING id
                        """,
                        user_id, job_id,
                    )
                if app_id:
                    rem_exists = await conn.fetchval("SELECT id FROM reminders WHERE application_id = $1", app_id)
                    if not rem_exists:
                        remind_at = datetime.now(_tz.utc) + timedelta(days=3)
                        await conn.execute(
                            """
                            INSERT INTO reminders (telegram_id, application_id, remind_at, reminder_type)
                            VALUES ($1, $2, $3, 'followup')
                            """,
                            user_id, app_id, remind_at,
                        )
            step_states["tracking"] = "✅"
            await _refresh_loading("✅ Done! Application tracked & reminder set.")

        except Exception as e:
            logger.error(f"Apply Smart generation failed for user {user_id}, job {job_id}: {e}")

            # Decrement usage count since it failed — user gets a free retry
            try:
                pool = _get_pool()
                async with pool.acquire() as conn:
                    await conn.execute(
                        "UPDATE users SET apply_smart_used = GREATEST(0, apply_smart_used - 1) WHERE telegram_id = $1",
                        user_id
                    )
            except Exception as db_e:
                logger.error(f"Failed to decrement usage count for user {user_id}: {db_e}")

            # Retry button so the user can try again without hunting for the job
            retry_kb = InlineKeyboardMarkup([[
                InlineKeyboardButton("🔄 Retry Apply Smart", callback_data=f"apply_smart_{job_id}")
            ]])

            error_str = str(e).lower()
            if "timeout" in error_str or "timed out" in error_str:
                err_msg = (
                    "⏱️ Our AI is under heavy load right now and timed out.\n"
                    "Your resume is perfectly fine! Your usage credit has been refunded.\n\n"
                    "Tap the button below to try again in a few minutes."
                )
            else:
                err_msg = (
                    "❌ Oops! Something went wrong while generating your Apply Kit.\n"
                    "Don't worry, your usage credit has been refunded.\n\n"
                    "Tap the button below to try again instantly!"
                )

            await context.bot.send_message(
                chat_id=user_id,
                text=err_msg,
                reply_markup=retry_kb,
            )

    asyncio.create_task(_generate_kit())


async def apply_smart_locked_callback(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Sunset notice."""
    query = update.callback_query
    if query:
        bot_name = (context.bot.first_name or "Froncy") if context and context.bot else "Froncy"
        await query.answer(f"Apply Smart is no longer available in {bot_name}.", show_alert=False)
