"""
Application builder for python-telegram-bot.
Assembles all handlers and returns the bot Application instance.
"""
import warnings
from telegram.warnings import PTBUserWarning

# Suppress harmless PTB user warnings regarding ConversationHandler per_message setting
warnings.filterwarnings("ignore", category=PTBUserWarning)

from telegram import Update, BotCommand
from telegram.ext import Application, CommandHandler, CallbackQueryHandler, MessageHandler, TypeHandler, ContextTypes, filters
from telegram.error import TelegramError
from loguru import logger
from config import settings
from utils.error_alert import send_error_alert

OFFICIAL_BOT_COMMANDS = [
    BotCommand("start", "Start Froncy or go to main menu"),
    BotCommand("jobs", "Browse today's jobs"),
    BotCommand("daily_feed", "Go to daily feed jobs"),
    BotCommand("tracker", "View and manage your applications"),
    BotCommand("refer", "Refer a friend and earn 5 free Pro days"),
    BotCommand("upgrade", "Upgrade to Pro (₹99/mo)"),
    BotCommand("profile", "Update your skills and preferences"),
    BotCommand("feedback", "Give feedback or report any bugs"),
    BotCommand("delete_account", "Permanently delete all your data"),
]

async def _post_init_commands(application: Application) -> None:
    """Set official Telegram menu commands so the Menu popup reflects active commands."""
    try:
        await application.bot.set_my_commands(OFFICIAL_BOT_COMMANDS)
        logger.info("Successfully updated Telegram bot commands via set_my_commands.")
    except Exception as e:
        logger.warning(f"Could not set Telegram bot commands: {e}")

from handlers.start import get_start_handler, experience_callback_handler, stale_onboarding_callback
from handlers.menu import menu_command, back_to_menu, submit_job_link_info_callback
from handlers.jobs import view_jobs, view_job_detail, save_job_callback, unsave_job_callback, save_manual_job_callback, unsave_manual_job_callback, jobs_filter_menu, handle_filter_toggle, daily_feed_command, remind_me_callback, remind_me_manual_callback, apply_smart_callback, apply_smart_locked_callback
from handlers.cover_letter import generate_cover_letter_callback, copy_cover_letter, coverletter_menu_handler
from handlers.resume import (
    view_resume, ats_analyze_prompt, ats_analyze_result, ats_analyze_job_callback,
    replace_resume_prompt, replace_resume_receive, generate_ats_pdf_callback,
    get_latex_code_callback, explore_loading_jobs_callback, resume_manual_fix_callback,
    resume_upload_new_callback, deleteresume_command, delete_resume_callback,
    view_profile, profile_refresh_resume_prompt, profile_skills_merge_callback,
    profile_skills_replace_callback, profile_skills_undo_callback,
)
from handlers.settings import (
    settings_command, status_command, view_saved_jobs,
    delete_account_prompt, delete_account_confirm,
    settings_edit_skills, settings_skill_toggle, settings_skills_done,
    settings_change_experience,
    settings_change_location, settings_location_save,
    settings_edit_role, settings_role_save,
    settings_alert_time, settings_alert_time_save,
    settings_change_batch, settings_batch_save,
    cancel_subscription_prompt, cancel_subscription_confirm,
    settings_add_custom_skill_prompt, settings_custom_skill_receive,
    settings_notifications, settings_toggle_notification,
    settings_instant_locked, settings_pause_menu,
    settings_pause_set, settings_pause_resume,
)
from handlers.payments import upgrade_command, checkout_handler
from handlers.tracker import (
    mark_applied_callback, tracker_dashboard, weekly_summary,
    manage_app_callback, update_app_status_callback
)
from handlers.admin import (
    get_addjob_handler, send_message_command, badresumes_command, getresume_command,
    fixresume_command, addbot_command, setcreator_command, addsource_command,
    delsource_command, listsources_command, bulkadd_command, syncnow_command,
    completerequest_command, admin_pingjob, pending_command, masstrial_command,
    refundrequest_command, jobdashboard_command, jobdashboard_callback,
    backfillskills_command, genpost_command, pitchjob_command,
    grantpro_command, granttrial_command, revokepro_command, probefaang_command
)
from handlers.guru import dashboard_command, broadcast_command, creator_command
from handlers.submissions import (
    handle_url_submission, URL_REGEX,
    sub_check_callback, sub_ignore_callback, sub_toggle_callback,
    sub_reject_callback,
    get_submission_conversation_handler,
    links_command, links_page_callback, sub_admin_view_callback,
    my_links_callback, my_links_page_callback,
)
from handlers.feedback import get_feedback_handler
from handlers.analytics import (
    analytics_command, analytics_page_callback, users_command, user_detail_command, users_page_callback,
    deleted_users_command, deleted_users_page_callback, alertstats_command
)
from handlers.refer import refer_command, refer_callback
from handlers.requests import (
    request_hr_callback, buy_hr_callback,
    request_resume_review_callback, buy_resume_review_callback,
)
from db.tracker import log_daily_active

from utils.messages import help_message


async def global_error_handler(update, context) -> None:
    """Catch-all error handler — fires when any Telegram handler raises an exception."""
    error = context.error

    # Build context string for the alert
    extra_parts = []
    if update and update.effective_user:
        extra_parts.append(f"user={update.effective_user.id}")
    if update and update.callback_query:
        extra_parts.append(f"callback={update.callback_query.data}")
    elif update and update.message:
        extra_parts.append(f"msg='{update.message.text or '(non-text)'}'")
    extra = " | ".join(extra_parts)

    logger.error(f"Unhandled exception in handler: {error}", exc_info=error)

    # Don't alert for benign Telegram errors (e.g. message not modified, user blocked bot)
    ignored = ("Message is not modified", "Query is too old", "bot was blocked")
    if isinstance(error, TelegramError) and any(msg in str(error) for msg in ignored):
        return

    try:
        await send_error_alert(
            bot=context.bot,
            source="Telegram Handler",
            error=error,
            extra=extra,
        )
    except Exception:
        pass  # Never let the alert crash the app


async def help_command(update, context):
    """Handle /help."""
    await update.message.reply_text(help_message(bot_name=context.bot.first_name), parse_mode="MarkdownV2")



def build_bot(token: str | None = None) -> Application:
    """Build and configure the Telegram bot application.
    
    In multi-tenant mode, pass a specific token for each Guru bot.
    Defaults to the primary TELEGRAM_BOT_TOKEN from settings.
    """
    from utils.constants import load_role_rules
    load_role_rules()
    logger.info("Building Telegram bot application...")
    
    from telegram.request import HTTPXRequest
    
    # Production-grade HTTP connection pool for Telegram API calls.
    # Default connection_pool_size=1 is a MASSIVE bottleneck — every API call
    # (query.answer, edit_message, send_message) queues behind a single TCP connection.
    # Bumping to 100 allows concurrent API calls and eliminates queueing delays.
    telegram_request = HTTPXRequest(
        connection_pool_size=100,
        pool_timeout=5.0,
        connect_timeout=5.0,
        read_timeout=10.0,
    )
    
    builder = (
        Application.builder()
        .token(token or settings.TELEGRAM_BOT_TOKEN)
        .request(telegram_request)
        .get_updates_request(telegram_request)
        .post_init(_post_init_commands)
    )
    
    # In production we handle webhooks via FastAPI, so the built-in Updater
    # (designed for polling) is dead weight. Disabling it saves memory and
    # removes overhead from process_update().
    if settings.ENVIRONMENT == "production":
        builder = builder.updater(None)
    
    app = builder.build()

    # ── Global Pre-Processor (runs before all other handlers, group=-1) ──
    async def _global_pre_processor(update: Update, context) -> None:
        """Instantly stop loading spinners, and log activity in the background.
        
        Also injects `bot_id` into context.bot_data so every handler can
        identify which Guru tenant this bot belongs to.
        """
        import asyncio
        
        if update.callback_query:
            pass
        
        # Inject tenant bot_id from the registry (set once at startup per app)
        # bot_data persists for the lifetime of the Application, so this is O(1)
        if "bot_id" not in context.bot_data:
            from bot_registry import get_bot_id_for_token
            token = context.bot.token
            bid = get_bot_id_for_token(token)
            context.bot_data["bot_id"] = bid if bid is not None else 1
                
        # Run DB tracking & unblock recovery in the background so it doesn't block the next handler
        if update.effective_user:
            asyncio.create_task(log_daily_active(update.effective_user.id))
            from utils.safe_send import mark_user_unblocked
            asyncio.create_task(mark_user_unblocked(update.effective_user.id))
            
    app.add_handler(TypeHandler(Update, _global_pre_processor), group=-1)

    # ── Real-time Block/Unblock Detector (RFC-002) ──
    async def _chat_member_update(update: Update, context) -> None:
        if update.my_chat_member:
            status = update.my_chat_member.new_chat_member.status
            user_id = update.my_chat_member.from_user.id
            from utils.safe_send import mark_user_blocked, mark_user_unblocked
            if status in ("kicked", "left"):
                logger.info(f"🚫 User {user_id} blocked/kicked bot (chat_member status={status})")
                await mark_user_blocked(user_id)
            elif status in ("member", "administrator"):
                logger.info(f"✅ User {user_id} unblocked/joined bot (chat_member status={status})")
                await mark_user_unblocked(user_id)

    from telegram.ext import ChatMemberHandler
    app.add_handler(ChatMemberHandler(_chat_member_update, ChatMemberHandler.MY_CHAT_MEMBER))

    app.add_handler(get_start_handler())
    # Fallback outside ConversationHandler so Step 3 experience buttons still complete onboarding
    # (and older onboarding buttons never spin forever) after container restarts.
    app.add_handler(CallbackQueryHandler(experience_callback_handler, pattern=r"^onboard_exp_\d+$"))
    app.add_handler(CallbackQueryHandler(stale_onboarding_callback, pattern=r"^(onboard_|skill_|skills_done|add_custom_skill)"))
    app.add_handler(get_feedback_handler())

    # Main Menu & Active Core Commands
    app.add_handler(CommandHandler("menu", menu_command))
    app.add_handler(CommandHandler("jobs", view_jobs))
    app.add_handler(CommandHandler("daily_feed", daily_feed_command))
    app.add_handler(CommandHandler("tracker", tracker_dashboard))
    app.add_handler(CommandHandler("refer", refer_command))
    app.add_handler(CommandHandler("upgrade", upgrade_command))
    app.add_handler(CommandHandler("profile", view_profile))
    app.add_handler(CommandHandler("delete_account", delete_account_prompt))

    # Muted/Deactivated commands (kept inactive so unrecognized/typo feedback is triggered):
    # app.add_handler(CommandHandler("coverletter", coverletter_menu_handler))
    # app.add_handler(CommandHandler("resume", view_resume))
    # app.add_handler(CommandHandler("deleteresume", deleteresume_command))
    # app.add_handler(CommandHandler("saved", view_saved_jobs))
    # app.add_handler(CommandHandler("settings", settings_command))
    # app.add_handler(CommandHandler("status", status_command))
    # app.add_handler(CommandHandler("help", help_command))

    # Admin Handlers
    app.add_handler(get_addjob_handler())
    app.add_handler(CommandHandler("addsource", addsource_command))
    app.add_handler(CommandHandler("delsource", delsource_command))
    app.add_handler(CommandHandler("bulkadd", bulkadd_command))
    app.add_handler(CommandHandler("listsources", listsources_command))
    app.add_handler(CommandHandler("syncnow", syncnow_command))
    app.add_handler(CommandHandler("probefaang", probefaang_command))
    app.add_handler(CommandHandler("backfillskills", backfillskills_command))
    app.add_handler(CommandHandler("completerequest", completerequest_command))
    app.add_handler(CommandHandler("pending", pending_command))
    app.add_handler(CommandHandler("masstrial", masstrial_command))
    app.add_handler(CommandHandler("refundrequest", refundrequest_command))
    app.add_handler(CommandHandler("pingjob", admin_pingjob))
    app.add_handler(CommandHandler("analytics", analytics_command))
    app.add_handler(CommandHandler("alertstats", alertstats_command))
    app.add_handler(CommandHandler("users",     users_command))
    app.add_handler(CommandHandler("user",      user_detail_command))
    app.add_handler(CommandHandler("deletedusers", deleted_users_command))
    app.add_handler(CommandHandler("send",      send_message_command))

    app.add_handler(CallbackQueryHandler(users_page_callback, pattern="^adm_users_\\d+$"))
    app.add_handler(CallbackQueryHandler(deleted_users_page_callback, pattern="^adm_delusers_\\d+$"))
    app.add_handler(CallbackQueryHandler(analytics_page_callback, pattern="^analytics_page_\\d+$"))
    app.add_handler(CommandHandler("send", send_message_command))
    app.add_handler(CommandHandler("badresumes", badresumes_command))
    app.add_handler(CommandHandler("getresume", getresume_command))
    app.add_handler(CommandHandler("fixresume", fixresume_command))
    app.add_handler(CommandHandler("addbot", addbot_command))
    app.add_handler(CommandHandler("setcreator", setcreator_command))
    app.add_handler(CommandHandler("jobdashboard", jobdashboard_command))
    app.add_handler(CommandHandler("jobstats", jobdashboard_command))
    app.add_handler(CallbackQueryHandler(jobdashboard_callback, pattern="^admin_refresh_jobdashboard$"))
    app.add_handler(CommandHandler(["genpost", "linkedinpost"], genpost_command))
    app.add_handler(CommandHandler(["pitchjob", "findjob"], pitchjob_command))
    app.add_handler(CommandHandler(["grantpro", "setpro"], grantpro_command))
    app.add_handler(CommandHandler(["granttrial", "settrial"], granttrial_command))
    app.add_handler(CommandHandler(["revokepro", "revokeplan"], revokepro_command))

    # ── Creator Dashboard (accessible to the Creator + super admin) ──
    app.add_handler(CommandHandler("dashboard", dashboard_command))
    app.add_handler(CommandHandler("broadcast", broadcast_command))
    app.add_handler(CommandHandler("creator", creator_command))

    # Community Job Submissions (admin checklist flow)
    app.add_handler(CommandHandler("links", links_command))
    app.add_handler(get_submission_conversation_handler())
    app.add_handler(CallbackQueryHandler(sub_check_callback,  pattern=r"^sub_check_\d+$"))
    app.add_handler(CallbackQueryHandler(sub_ignore_callback, pattern=r"^sub_ignore_\d+$"))
    app.add_handler(CallbackQueryHandler(sub_toggle_callback, pattern=r"^sub_toggle_\d+_\w+$"))
    app.add_handler(CallbackQueryHandler(sub_reject_callback, pattern=r"^sub_reject_\d+$"))
    app.add_handler(CallbackQueryHandler(links_page_callback, pattern=r"^links_page_\d+$"))
    app.add_handler(CallbackQueryHandler(sub_admin_view_callback, pattern=r"^sub_admin_view_\d+$"))

    # User: My Submitted Links Dashboard
    # app.add_handler(CommandHandler("my_links", my_links_callback))
    app.add_handler(CallbackQueryHandler(my_links_callback, pattern="^my_links$"))
    app.add_handler(CallbackQueryHandler(my_links_page_callback, pattern=r"^my_links_page_\d+$"))

    # Navigation Callbacks
    app.add_handler(CallbackQueryHandler(back_to_menu, pattern="^back_menu$"))
    app.add_handler(CallbackQueryHandler(submit_job_link_info_callback, pattern="^submit_job_link_info$"))
    app.add_handler(CallbackQueryHandler(view_jobs, pattern="^menu_jobs$"))
    app.add_handler(CallbackQueryHandler(daily_feed_command, pattern="^menu_daily$"))
    app.add_handler(CallbackQueryHandler(view_profile, pattern="^(menu_resume|menu_profile)$"))
    app.add_handler(CallbackQueryHandler(view_saved_jobs, pattern="^menu_saved$"))
    app.add_handler(CallbackQueryHandler(view_profile, pattern="^(menu_settings|settings_main)$"))
    app.add_handler(CallbackQueryHandler(upgrade_command, pattern="^menu_upgrade$"))
    app.add_handler(CallbackQueryHandler(coverletter_menu_handler, pattern="^menu_coverletter$"))
    app.add_handler(CallbackQueryHandler(refer_callback, pattern="^menu_refer$"))
    
    # Job Details / Interaction
    app.add_handler(CallbackQueryHandler(view_job_detail, pattern="^(job_view_|manual_view_|revisit_manual_)"))
    app.add_handler(CallbackQueryHandler(save_job_callback, pattern="^job_save_"))
    app.add_handler(CallbackQueryHandler(unsave_job_callback, pattern="^job_unsave_"))
    app.add_handler(CallbackQueryHandler(save_manual_job_callback, pattern="^manual_job_save_"))
    app.add_handler(CallbackQueryHandler(unsave_manual_job_callback, pattern="^manual_job_unsave_"))
    app.add_handler(CallbackQueryHandler(view_jobs, pattern="^jobs_page_"))
    app.add_handler(CallbackQueryHandler(jobs_filter_menu, pattern="^jobs_filter_menu$"))
    app.add_handler(CallbackQueryHandler(handle_filter_toggle, pattern="^filter_"))
    app.add_handler(CallbackQueryHandler(view_jobs, pattern="^menu_jobs_filtered$"))
    app.add_handler(CallbackQueryHandler(remind_me_callback, pattern="^remind_job_"))
    app.add_handler(CallbackQueryHandler(remind_me_manual_callback, pattern="^remind_manual_"))
    app.add_handler(CallbackQueryHandler(apply_smart_callback, pattern="^apply_smart_\\d+$"))
    app.add_handler(CallbackQueryHandler(apply_smart_locked_callback, pattern="^apply_smart_locked$"))

    # Cover Letter Callbacks
    app.add_handler(CallbackQueryHandler(copy_cover_letter, pattern="^(manual_)?cl_copy_"))
    app.add_handler(CallbackQueryHandler(generate_cover_letter_callback, pattern="^(manual_)?cl_(generate|regen|tone)_"))



    # Resume/ATS & Profile Callbacks
    app.add_handler(CallbackQueryHandler(profile_refresh_resume_prompt, pattern="^profile_refresh_resume$"))
    app.add_handler(CallbackQueryHandler(profile_skills_merge_callback, pattern="^profile_skills_merge$"))
    app.add_handler(CallbackQueryHandler(profile_skills_replace_callback, pattern="^profile_skills_replace$"))
    app.add_handler(CallbackQueryHandler(profile_skills_undo_callback, pattern="^profile_skills_undo$"))
    app.add_handler(CallbackQueryHandler(replace_resume_prompt, pattern="^resume_upload$"))
    app.add_handler(CallbackQueryHandler(delete_resume_callback, pattern="^delete_resume_confirm$"))
    app.add_handler(CallbackQueryHandler(ats_analyze_prompt, pattern="^ats_analyze$"))
    app.add_handler(CallbackQueryHandler(ats_analyze_job_callback, pattern="^(manual_)?ats_job_"))
    app.add_handler(CallbackQueryHandler(generate_ats_pdf_callback, pattern="^gen_ats_pdf_"))
    app.add_handler(CallbackQueryHandler(get_latex_code_callback, pattern="^get_latex_"))
    app.add_handler(CallbackQueryHandler(explore_loading_jobs_callback, pattern="^explore_loading_jobs$"))
    app.add_handler(CallbackQueryHandler(resume_manual_fix_callback, pattern="^resume_manual_fix$"))
    app.add_handler(CallbackQueryHandler(resume_upload_new_callback, pattern="^resume_upload_new$"))
    app.add_handler(MessageHandler(filters.Document.PDF, replace_resume_receive))
    async def text_router(update, context):
        from handlers.company_settings import handle_company_search_text
        if await handle_company_search_text(update, context):
            return
        text = update.message.text or update.message.caption or ""
        if context.user_data.get("awaiting_settings_custom_skill"):
            await settings_custom_skill_receive(update, context)
        elif context.user_data.get("awaiting_settings_experience"):
            from handlers.settings import settings_experience_receive
            await settings_experience_receive(update, context)
        elif context.user_data.get("awaiting_settings_role"):
            from handlers.settings import settings_role_custom_receive
            await settings_role_custom_receive(update, context)
        elif URL_REGEX.search(text):
            await update.message.reply_text(
                "ℹ️ <b>Job Link Submissions Paused</b>\n\n"
                "External link submissions are currently paused while we focus on delivering direct, instant job alerts from company career pages.\n\n"
                "👉 Type /menu to browse fresh opportunities!",
                parse_mode="HTML"
            )
        else:
            await ats_analyze_result(update, context)

    async def unknown_command_handler(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        """Handle unrecognized or mistyped slash commands."""
        if not update.message or not update.message.text:
            return
        import html
        from telegram import InlineKeyboardMarkup, InlineKeyboardButton
        cmd = update.message.text.split()[0]
        kb = InlineKeyboardMarkup([
            [InlineKeyboardButton("🏠 Main Menu", callback_data="back_menu")]
        ])
        await update.message.reply_text(
            f"⚠️ <b>Command is incorrect</b> (<code>{html.escape(cmd)}</code>)\n\n"
            "Please check the spelling or tap below to open the main menu:",
            reply_markup=kb,
            parse_mode="HTML"
        )

    app.add_handler(MessageHandler(filters.COMMAND | filters.Regex(r"^/"), unknown_command_handler))
    app.add_handler(MessageHandler((filters.TEXT | filters.PHOTO) & ~filters.COMMAND & ~filters.Regex(r"^/"), text_router))

    # Tracker & Analytics
    app.add_handler(CallbackQueryHandler(mark_applied_callback, pattern="^(manual_)?applied_"))
    app.add_handler(CallbackQueryHandler(tracker_dashboard, pattern="^tracker"))
    app.add_handler(CallbackQueryHandler(manage_app_callback, pattern="^manage_app_"))
    app.add_handler(CallbackQueryHandler(update_app_status_callback, pattern="^updapp_"))
    app.add_handler(CallbackQueryHandler(weekly_summary, pattern="^weekly_summary$"))
    
    # Settings Callbacks
    app.add_handler(CallbackQueryHandler(status_command, pattern="^settings_status$"))
    app.add_handler(CallbackQueryHandler(settings_edit_skills, pattern="^settings_skills$"))
    app.add_handler(CallbackQueryHandler(settings_skill_toggle, pattern="^skill_"))
    app.add_handler(CallbackQueryHandler(settings_add_custom_skill_prompt, pattern="^add_custom_skill$"))
    app.add_handler(CallbackQueryHandler(settings_skills_done, pattern="^skills_done$"))
    app.add_handler(CallbackQueryHandler(settings_change_experience, pattern="^settings_experience$"))
    app.add_handler(CallbackQueryHandler(settings_change_location, pattern="^settings_location$"))
    app.add_handler(CallbackQueryHandler(settings_location_save, pattern="^setloc_"))
    app.add_handler(CallbackQueryHandler(settings_edit_role, pattern="^settings_role$"))
    app.add_handler(CallbackQueryHandler(settings_role_save, pattern="^setrole_"))
    app.add_handler(CallbackQueryHandler(settings_alert_time, pattern="^settings_alert_time$"))
    app.add_handler(CallbackQueryHandler(settings_alert_time_save, pattern="^setalert_"))
    # Company Preferences & Filtering Callbacks (RFC-004)
    from handlers.company_settings import (
        company_action_callback,
        settings_companies_menu,
        settings_comp_mode_toggle,
        settings_comp_search_start,
        settings_comp_bundles,
        settings_comp_directory,
        handle_bundle_follow_callback,
        settings_comp_edit_follows,
        handle_menu_unfollow_callback,
        settings_comp_edit_mutes,
        handle_menu_unmute_callback,
    )
    app.add_handler(CallbackQueryHandler(company_action_callback, pattern=r"^cf_(fw|unfw|mt|unmt):"))
    app.add_handler(CallbackQueryHandler(settings_companies_menu, pattern="^settings_companies$"))
    app.add_handler(CallbackQueryHandler(settings_comp_mode_toggle, pattern="^settings_comp_mode_(all|watchlist)$"))
    app.add_handler(CallbackQueryHandler(settings_comp_search_start, pattern="^settings_comp_search$"))
    app.add_handler(CallbackQueryHandler(settings_comp_bundles, pattern="^settings_comp_bundles$"))
    app.add_handler(CallbackQueryHandler(settings_comp_directory, pattern="^settings_comp_directory$"))
    app.add_handler(CallbackQueryHandler(handle_bundle_follow_callback, pattern=r"^cf_bdl_\d+$"))
    app.add_handler(CallbackQueryHandler(settings_comp_edit_follows, pattern=r"^settings_comp_edit_follows(:\d+)?$"))
    app.add_handler(CallbackQueryHandler(handle_menu_unfollow_callback, pattern=r"^cf_unfw_menu:\d+(:\d+)?$"))
    app.add_handler(CallbackQueryHandler(settings_comp_edit_mutes, pattern=r"^settings_comp_edit_mutes(:\d+)?$"))
    app.add_handler(CallbackQueryHandler(handle_menu_unmute_callback, pattern=r"^cf_unmt_menu:\d+(:\d+)?$"))

    # Notification Preferences Callbacks (RFC-002)
    app.add_handler(CallbackQueryHandler(settings_notifications, pattern="^settings_notifications$"))
    app.add_handler(CallbackQueryHandler(settings_toggle_notification, pattern="^notif_set_"))
    app.add_handler(CallbackQueryHandler(settings_instant_locked, pattern="^notif_set_instant_locked$"))
    app.add_handler(CallbackQueryHandler(settings_pause_menu, pattern="^notif_pause_menu$"))
    app.add_handler(CallbackQueryHandler(settings_pause_set, pattern="^notif_pause_set_"))
    app.add_handler(CallbackQueryHandler(settings_pause_resume, pattern="^notif_pause_resume$"))
    app.add_handler(CallbackQueryHandler(settings_change_batch, pattern="^settings_batch$"))
    app.add_handler(CallbackQueryHandler(settings_batch_save, pattern="^setbatch_"))
    app.add_handler(CallbackQueryHandler(delete_account_prompt, pattern="^settings_delete$"))
    app.add_handler(CallbackQueryHandler(delete_account_confirm, pattern="^confirm_delete_yes$"))
    app.add_handler(CallbackQueryHandler(cancel_subscription_prompt, pattern="^settings_cancel_sub$"))
    app.add_handler(CallbackQueryHandler(cancel_subscription_confirm, pattern="^confirm_cancel_sub$"))

    # Upgrade/Payments Callbacks
    app.add_handler(CallbackQueryHandler(checkout_handler, pattern="^upgrade_(pro|proplus|premium)$"))

    # HR Contact & Resume Review Requests (Monetization V2)
    app.add_handler(CallbackQueryHandler(request_hr_callback, pattern=r"^req_hr_(alert_)?\d+$"))
    app.add_handler(CallbackQueryHandler(buy_hr_callback, pattern=r"^buy_hr_\d+$"))
    app.add_handler(CallbackQueryHandler(request_resume_review_callback, pattern="^req_resume_review$"))
    app.add_handler(CallbackQueryHandler(buy_resume_review_callback, pattern="^buy_resume_review$"))

    # Global error handler — alerts admin on any unhandled exception
    app.add_error_handler(global_error_handler)

    logger.info("Bot application built successfully.")
    return app
