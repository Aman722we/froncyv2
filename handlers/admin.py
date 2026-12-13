"""
Admin handlers for FroncyBot.
Includes the /addjob command to manually curate jobs,
and /send + /broadcast to message individual or all users.
"""
import html
import telegram
from telegram import Update, ReplyKeyboardMarkup, ReplyKeyboardRemove
from telegram.ext import (
    ContextTypes,
    ConversationHandler,
    CommandHandler,
    MessageHandler,
    filters,
)
from loguru import logger
from config import settings
from db.manual_jobs import add_manual_job
from db.users import get_all_users

WAITING_FOR_JOB_TEXT = 1


async def addjob_start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    """Start the /addjob flow (Admin only)."""
    user_id = update.effective_user.id
    logger.info(f"User {user_id} requested /addjob. Admin ID is {settings.ADMIN_TELEGRAM_ID}")
    if user_id != settings.ADMIN_TELEGRAM_ID:
        logger.warning(f"Unauthorized access to /addjob by {user_id}")
        return ConversationHandler.END

    await update.message.reply_text(
        "📝 <b>Add Manual Job</b>\n\n"
        "Send me the job details exactly in this format:\n\n"
        "React Developer - Oracle\n"
        "Job link: https://wellfound-react-remote-us\n"
        "📍 Remote - US | 6 month Internship | 25K/Month\n"
        "🎓 2025/2026 | 2-4 YOE  (batches optional, YOE can be range like 2-4 or single like 1+)\n"
        "🏷 Typescript, React, Next.Js, CSS, Git\n"
        "⏰ 22d ago  (Optional)\n"
        "👤 Founder | John Doe | john@company.com | https://linkedin.com/in/johndoe  (Optional, for Apply Smart)\n\n"
        "<b>👤 Format:</b> Role | Name | Email | LinkedIn URL\n"
        "All 👤 fields after Name are optional. Include as many as you have.\n\n"
        "Type /cancel to abort.",
        parse_mode="HTML",
        disable_web_page_preview=True,
    )
    return WAITING_FOR_JOB_TEXT


async def parse_and_add_job(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    """Parse the admin's message and insert into the DB."""
    text = update.message.text.strip()
    lines = [line.strip() for line in text.split("\n") if line.strip()]

    if len(lines) < 5:
        await update.message.reply_text(
            "⚠️ <b>Not enough lines.</b>\n\n"
            "The job needs to be at least 5 lines long.\n"
            "👉 <b>Paste the corrected job again</b>, or type /cancel to abort.",
            parse_mode="HTML"
        )
        return WAITING_FOR_JOB_TEXT

    try:
        # Line 1: Title - Company
        title_company = lines[0].split("-", 1)
        title = title_company[0].strip()
        company = title_company[1].strip() if len(title_company) > 1 else "Unknown"

        # Line 2: URL
        url_line = lines[1]
        url = url_line.replace("Job link:", "").strip()

        # Line 3: Location | Job Type | Salary
        loc_type_sal = lines[2].replace("📍", "").split("|")
        location = loc_type_sal[0].strip() if len(loc_type_sal) > 0 else "Remote"
        
        job_type_str = loc_type_sal[1].strip() if len(loc_type_sal) > 1 else "Fulltime"
        job_type = "internship" if "intern" in job_type_str.lower() else "fulltime"
        duration = job_type_str if job_type == "internship" else None
        
        salary = loc_type_sal[2].strip() if len(loc_type_sal) > 2 else "Not disclosed"

        # Line 4: Batches | YOE
        batch_yoe = lines[3].replace("🎓", "").split("|")
        batch_str = batch_yoe[0].strip()
        
        yoe_str = "0"
        if len(batch_yoe) > 1:
            yoe_str = batch_yoe[1].strip()
        elif "yoe" in batch_str.lower():
            yoe_str = batch_str
            batch_str = ""

        batches = []
        if batch_str:
            parts = batch_str.split("/")
            for p in parts:
                p = p.strip()
                if p.isdigit():
                    batches.append(int(p))
        
        import re
        min_yoe = 0
        yoe_digits = re.findall(r'\d+', yoe_str)
        if yoe_digits:
            min_yoe = int(yoe_digits[0])  # Take the minimum (first) number in a range like "2-4"

        # Line 5: Skills
        skills_str = lines[4].replace("🏷", "").strip()
        skills = [s.strip() for s in skills_str.split(",")]

        # Line 6: Time (Optional)
        posted_at = None
        if len(lines) > 5 and "⏰" in lines[5]:
            time_str = lines[5].replace("⏰", "").replace("ago", "").replace("(Optional)", "").strip()
            from datetime import datetime, timedelta, timezone
            try:
                num = int(''.join(filter(str.isdigit, time_str)))
                if 'd' in time_str:
                    posted_at = datetime.now(timezone.utc) - timedelta(days=num)
                elif 'h' in time_str:
                    posted_at = datetime.now(timezone.utc) - timedelta(hours=num)
            except Exception:
                pass

        # Line 7: Hiring Manager (Optional) — for Apply Smart
        # Format: 👤 Role | Name | email | linkedin_url
        hm_role_val = hm_name_val = hm_email_val = hm_linkedin_val = None
        for line in lines[5:]:
            if "👤" in line:
                hm_raw = line.replace("👤", "").strip()
                hm_parts = [p.strip() for p in hm_raw.split("|")]
                if len(hm_parts) >= 1:
                    hm_role_val = hm_parts[0] or None
                if len(hm_parts) >= 2:
                    hm_name_val = hm_parts[1] or None
                if len(hm_parts) >= 3:
                    val = hm_parts[2]
                    if "@" in val:
                        hm_email_val = val
                    elif "linkedin" in val.lower():
                        hm_linkedin_val = val
                if len(hm_parts) >= 4:
                    val = hm_parts[3]
                    if "linkedin" in val.lower():
                        hm_linkedin_val = val
                    elif "@" in val:
                        hm_email_val = val
                break

        # Insert DB
        data = {
            "title": title,
            "company": company,
            "url": url,
            "location": location,
            "salary": salary,
            "job_type": job_type,
            "duration": duration,
            "skills": skills,
            "min_yoe": min_yoe,
            "eligible_batches": batches,
            "added_by": update.effective_user.id,
            "posted_at": posted_at,
            "hm_name": hm_name_val,
            "hm_role": hm_role_val,
            "hm_email": hm_email_val,
            "hm_linkedin": hm_linkedin_val,
        }
        
        job_id = await add_manual_job(data)

        await update.message.reply_text(
            f"✅ <b>Job Added successfully!</b>\n"
            f"ID: {job_id}\n"
            f"{title} @ {company}",
            parse_mode="HTML"
        )
        return ConversationHandler.END

    except telegram.error.TimedOut:
        logger.warning("Telegram timeout while replying to /addjob, but job might be saved.")
        return ConversationHandler.END
    except Exception as e:
        logger.error(f"Error parsing manual job: {e}")
        await update.message.reply_text(
            f"⚠️ <b>Format Error:</b> {str(e)}\n\n"
            "Please check the formatting (make sure there are | dividers, etc).\n"
            "👉 <b>Paste the corrected job again</b>, or type /cancel to abort.",
            parse_mode="HTML"
        )
        return WAITING_FOR_JOB_TEXT


async def send_message_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Send a direct message to a user. Format: /send <telegram_id> <message>"""
    user_id = update.effective_user.id
    if user_id != settings.ADMIN_TELEGRAM_ID:
        return

    if len(context.args) < 2:
        await update.message.reply_text("Usage: `/send <telegram_id> <message>`", parse_mode="MarkdownV2")
        return

    try:
        target_id = int(context.args[0])
        message_text = " ".join(context.args[1:])
        
        await context.bot.send_message(
            chat_id=target_id,
            text=message_text
        )
        await update.message.reply_text(f"✅ Message sent successfully to `{target_id}`.", parse_mode="MarkdownV2")
    except ValueError:
        await update.message.reply_text("❌ Invalid Telegram ID format.")
    except Exception as e:
        logger.error(f"Error sending message to {target_id}: {e}")
        await update.message.reply_text(f"❌ Failed to send message: {e}")


async def cancel_addjob(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    """Cancel /addjob."""
    await update.message.reply_text("❌ Cancelled adding job.")
    return ConversationHandler.END


def get_addjob_handler() -> ConversationHandler:
    return ConversationHandler(
        entry_points=[CommandHandler("addjob", addjob_start)],
        states={
            WAITING_FOR_JOB_TEXT: [
                MessageHandler(filters.TEXT & ~filters.COMMAND, parse_and_add_job)
            ]
        },
        fallbacks=[CommandHandler("cancel", cancel_addjob)],
    )


async def send_message_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """/send <user_id> <message> — Admin only. DM a specific user from the bot."""
    user_id = update.effective_user.id
    if user_id != settings.ADMIN_TELEGRAM_ID:
        return  # Silently ignore unauthorized users

    # Usage check
    if not context.args or len(context.args) < 2:
        await update.message.reply_text(
            "⚠️ <b>Usage:</b> /send &lt;user_id&gt; &lt;message&gt;\n\n"
            "Example:\n<code>/send 7963303313 Hey! The bug is now fixed.</code>",
            parse_mode="HTML"
        )
        return

    # Parse target ID and message
    try:
        target_id = int(context.args[0])
    except ValueError:
        await update.message.reply_text("❌ Invalid user ID. It must be a number.")
        return

    message_text = " ".join(context.args[1:])

    # Send the message
    try:
        await context.bot.send_message(chat_id=target_id, text=message_text)
        await update.message.reply_text(
            f"✅ Message sent successfully to <code>{target_id}</code>!",
            parse_mode="HTML"
        )
        logger.info(f"Admin sent message to {target_id}: {message_text}")
    except telegram.error.Forbidden:
        await update.message.reply_text(
            f"❌ Failed: User <code>{target_id}</code> has <b>blocked the bot</b> or never started it.",
            parse_mode="HTML"
        )
    except telegram.error.BadRequest as e:
        await update.message.reply_text(f"❌ Bad request: {e}")
    except Exception as e:
        logger.error(f"Error sending message to {target_id}: {e}")
        await update.message.reply_text(f"❌ Unexpected error: {e}")


async def broadcast_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """/broadcast <message> - Send a message to all users of THIS bot (tenant-scoped)."""
    user_id = update.effective_user.id
    if user_id != settings.ADMIN_TELEGRAM_ID:
        return

    if not context.args:
        await update.message.reply_text(
            "📢 <b>Usage:</b> /broadcast &lt;message&gt;\n\n"
            "Example:\n<code>/broadcast 🚀 New features just dropped! Check the bot now.</code>\n\n"
            "Broadcasts are scoped to <b>this bot's users only</b>.",
            parse_mode="HTML"
        )
        return

    message_text = " ".join(context.args)
    
    # Get the bot_id for this tenant from context (injected by the pre-processor)
    bot_id = context.bot_data.get("bot_id")
    all_user_ids = await get_all_users(bot_id=bot_id)

    if not all_user_ids:
        await update.message.reply_text("❌ No onboarded users found for this bot.")
        return

    bot_label = f"bot_id={bot_id}" if bot_id else "all bots (super-admin)"
    status_msg = await update.message.reply_text(
        f"📢 Broadcasting to <b>{len(all_user_ids)}</b> users ({bot_label})...",
        parse_mode="HTML"
    )

    sent = 0
    failed = 0
    blocked = 0

    import asyncio
    from telegram.error import Forbidden, RetryAfter

    for tid in all_user_ids:
        try:
            await context.bot.send_message(chat_id=tid, text=message_text)
            sent += 1
            await asyncio.sleep(0.05)  # 20 messages per second max to avoid rate limits
        except Forbidden:
            blocked += 1
        except RetryAfter as e:
            logger.warning(f"Rate limited by Telegram. Sleeping for {e.retry_after} seconds...")
            await asyncio.sleep(e.retry_after)
            try:
                await context.bot.send_message(chat_id=tid, text=message_text)
                sent += 1
            except Exception:
                failed += 1
        except Exception as e:
            logger.warning(f"Broadcast failed for {tid}: {e}")
            failed += 1

    await status_msg.edit_text(
        f"✅ <b>Broadcast complete!</b>\n\n"
        f"📨 Sent: <b>{sent}</b>\n"
        f"🚫 Blocked: <b>{blocked}</b>\n"
        f"❌ Failed: <b>{failed}</b>",
        parse_mode="HTML"
    )
    logger.info(f"Broadcast done. Sent={sent}, Blocked={blocked}, Failed={failed}")


async def badresumes_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """/badresumes — Admin only. Show queue of users needing a manual resume fix."""
    user_id = update.effective_user.id
    if user_id != settings.ADMIN_TELEGRAM_ID:
        return

    from db.users import get_users_needing_manual_resume

    queue = await get_users_needing_manual_resume()

    if not queue:
        await update.message.reply_text(
            "✅ <b>No pending manual resume fixes!</b>\n\nThe queue is empty.",
            parse_mode="HTML"
        )
        return

    lines = [f"🛠 <b>Manual Resume Fix Queue</b> ({len(queue)} user(s))\n"]
    for i, u in enumerate(queue, 1):
        uname = f"@{u['username']}" if u.get("username") else "(no username)"
        name = u.get("first_name", "Unknown")
        file = u.get("resume_filename", "N/A")
        uid = u["telegram_id"]
        lines.append(
            f"{i}. <b>{name}</b> {uname}\n"
            f"   🆔 <code>{uid}</code>\n"
            f"   📄 {file}\n"
            f"   📥 /getresume {uid}\n"
            f"   📤 /fixresume {uid}"
        )

    await update.message.reply_text("\n\n".join(lines), parse_mode="HTML")


async def getresume_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """/getresume <user_id> — Admin only. Download the raw broken PDF for a specific user."""
    user_id = update.effective_user.id
    if user_id != settings.ADMIN_TELEGRAM_ID:
        return

    if not context.args:
        await update.message.reply_text(
            "⚠️ <b>Usage:</b> /getresume &lt;user_id&gt;\n\n"
            "Example:\n<code>/getresume 1384292160</code>",
            parse_mode="HTML"
        )
        return

    try:
        target_id = int(context.args[0])
    except ValueError:
        await update.message.reply_text("❌ Invalid user ID. It must be a number.")
        return

    from db.users import get_raw_resume_bytes, get_user
    bot_id = context.bot_data.get('bot_id', 1)
    user = await get_user(target_id, bot_id=bot_id)
    
    if not user:
        await update.message.reply_text("❌ User not found.")
        return
        
    resume_url = user.get("resume_url")
    if resume_url:
        await update.message.reply_document(
            document=resume_url,
            filename=user.get("resume_filename") or f"resume_{target_id}.pdf",
            caption=f"Here is the resume for user <code>{target_id}</code>.",
            parse_mode="HTML"
        )
        return

    # Fallback for very old users before migration
    raw_bytes, filename = await get_raw_resume_bytes(target_id, bot_id=bot_id)
    if raw_bytes:
        await update.message.reply_document(
            document=raw_bytes,
            filename=filename or f"resume_{target_id}.pdf",
            caption=f"Here is the raw resume for user <code>{target_id}</code>.",
            parse_mode="HTML"
        )
        return
        
    # Fallback to resume_text
    if user and user.get("resume_text"):
        text = user["resume_text"]
        safe_text = text[:4000] # Telegram limit
        await update.message.reply_text(f"⚠️ No raw PDF found, but here is the parsed text:\n\n{safe_text}")
    else:
        await update.message.reply_text("❌ No raw resume or parsed text found for this user in the database.")


async def fixresume_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """/fixresume <user_id> — Admin only. Upload a fixed PDF for a specific user."""
    user_id = update.effective_user.id
    if user_id != settings.ADMIN_TELEGRAM_ID:
        return

    if not context.args:
        await update.message.reply_text(
            "⚠️ <b>Usage:</b> /fixresume &lt;user_id&gt;\n\n"
            "Example:\n<code>/fixresume 1384292160</code>",
            parse_mode="HTML"
        )
        return

    try:
        target_id = int(context.args[0])
    except ValueError:
        await update.message.reply_text("❌ Invalid user ID. It must be a number.")
        return

    # Put admin in the upload state with the target user set
    context.user_data["waiting_for_fixresume_upload"] = True
    context.user_data["fixresume_target_user_id"] = target_id

    from db.users import get_user
    bot_id = context.bot_data.get('bot_id', 1)
    target = await get_user(target_id, bot_id=bot_id)
    if not target:
        await update.message.reply_text("❌ User not found on this bot.")
        return
    name = target.get("first_name", "Unknown") if target else "Unknown"
    filename = target.get("resume_filename", "N/A") if target else "N/A"

    await update.message.reply_text(
        f"📎 <b>Fix Resume for {name}</b> (<code>{target_id}</code>)\n"
        f"📄 Current file: {filename}\n\n"
        "Now send me the <b>fixed PDF</b>. I'll save it to their profile and notify them automatically.",
        parse_mode="HTML"
    )
    logger.info(f"Admin initiated manual resume fix for user {target_id}")


async def addbot_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """/addbot <token> <guru_name> [split%] — Admin only. Register a new Creator bot."""
    user_id = update.effective_user.id
    logger.info(f"/addbot received from user_id={user_id}, ADMIN_TELEGRAM_ID={settings.ADMIN_TELEGRAM_ID}")
    if user_id != settings.ADMIN_TELEGRAM_ID:
        logger.warning(f"/addbot rejected: user {user_id} is not admin ({settings.ADMIN_TELEGRAM_ID})")
        return

    args = context.args
    if not args or len(args) < 2:
        await update.message.reply_text(
            "⚙️ <b>Usage:</b> /addbot &lt;token&gt; &lt;creator_name&gt; [split_pct]\n\n"
            "Example:\n"
            "<code>/addbot 1234567890:ABCDEFGH CodeWithRahul 50</code>\n\n"
            "• <b>token</b>: Telegram bot token from BotFather\n"
            "• <b>creator_name</b>: Display name for the Creator\n"
            "• <b>split_pct</b>: Revenue split % for Creator (default: 50)",
            parse_mode="HTML",
        )
        return

    new_token = args[0]
    guru_name = args[1]
    split_pct = int(args[2]) if len(args) >= 3 and args[2].isdigit() else 50

    await update.message.reply_text(f"⏳ Registering bot for <b>{guru_name}</b>...", parse_mode="HTML")

    try:
        # 1. Fetch bot info from Telegram to get the username
        from telegram import Bot
        temp_bot = Bot(token=new_token)
        bot_info = await temp_bot.get_me()
        bot_username = bot_info.username

        # 2. Register in DB
        from db.bots import register_bot
        bot_cfg = await register_bot(
            bot_token=new_token,
            bot_username=bot_username,
            guru_name=guru_name,
            split_percentage=split_pct,
        )
        bot_id = bot_cfg["id"]

        # 3. Boot the PTB Application in-memory
        from bot import build_bot
        from bot_registry import add_bot, get_app_for_token
        from config import settings as _s
        
        app = await add_bot(new_token, bot_id, build_fn=build_bot)

        # 4. Set Telegram webhook
        if _s.ENVIRONMENT == "production":
            import os
            webhook_base = _s.WEBHOOK_URL or os.getenv("RAILWAY_PUBLIC_DOMAIN") or ""
            if webhook_base:
                webhook_base = webhook_base if webhook_base.startswith("http") else f"https://{webhook_base}"
                await app.bot.set_webhook(url=f"{webhook_base.rstrip('/')}/webhook/{new_token}")

        await update.message.reply_text(
            f"✅ <b>Creator Bot Registered!</b>\n\n"
            f"🤖 @{bot_username}\n"
            f"👤 Creator: {guru_name}\n"
            f"💸 Revenue Split: {split_pct}% to Creator\n"
            f"🆔 bot_id: {bot_id}\n\n"
            f"Webhook is set. The bot is live! 🚀\n\n"
            f"<b>Next step:</b> Ask the Creator for their Telegram ID, then run:\n"
            f"<code>/setcreator {bot_id} &lt;their_telegram_id&gt;</code>",
            parse_mode="HTML",
        )
        logger.info(f"Admin registered new Guru bot @{bot_username} (bot_id={bot_id})")

    except Exception as e:
        await update.message.reply_text(f"❌ Failed to register bot: <code>{e}</code>", parse_mode="HTML")
        logger.error(f"addbot_command failed: {e}", exc_info=True)


async def setcreator_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """/setcreator <bot_id> <creator_telegram_id> — Admin only. Link a Creator's Telegram ID to their bot.

    This gives the Creator access to /dashboard and /broadcast inside their bot.

    Usage:
      /setcreator 2 987654321
    """
    user_id = update.effective_user.id
    if user_id != settings.ADMIN_TELEGRAM_ID:
        return

    args = context.args
    if not args or len(args) < 2 or not args[0].isdigit() or not args[1].isdigit():
        await update.message.reply_text(
            "⚙️ <b>Usage:</b> /setcreator &lt;bot_id&gt; &lt;creator_telegram_id&gt;\n\n"
            "Example:\n<code>/setcreator 2 987654321</code>\n\n"
            "Get the Creator's Telegram ID by asking them to forward a message to @userinfobot.",
            parse_mode="HTML",
        )
        return

    bot_id          = int(args[0])
    creator_tg_id   = int(args[1])

    from db.bots import set_guru_telegram_id, get_bot_by_id
    bot_cfg = await get_bot_by_id(bot_id)
    if not bot_cfg:
        await update.message.reply_text(f"❌ No bot found with bot_id={bot_id}.")
        return

    success = await set_guru_telegram_id(bot_id, creator_tg_id)
    if success:
        await update.message.reply_text(
            f"✅ <b>Creator linked!</b>\n\n"
            f"Bot: @{bot_cfg['bot_username']} (id={bot_id})\n"
            f"Creator Telegram ID: <code>{creator_tg_id}</code>\n\n"
            f"The Creator can now use <b>/dashboard</b>, <b>/broadcast</b>, and <b>/creator</b> inside their bot.",
            parse_mode="HTML",
        )
        logger.info(f"Admin linked creator_telegram_id={creator_tg_id} to bot_id={bot_id}")
    else:
        await update.message.reply_text(f"❌ Failed to link. Check that bot_id={bot_id} exists.")



async def delsource_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """/delsource <id> - Delete a career source."""
    user_id = update.effective_user.id
    if user_id != settings.ADMIN_TELEGRAM_ID:
        return
        
    args = context.args
    if not args or not args[0].isdigit():
        await update.message.reply_text("Usage: /delsource <id>")
        return
        
    source_id = int(args[0])
    from db.connection import get_pool
    pool = get_pool()
    async with pool.acquire() as conn:
        res = await conn.execute("DELETE FROM career_sources WHERE id = $1", source_id)
        if res == "DELETE 1":
            await update.message.reply_text(f"\u2705 Deleted source {source_id}")
        else:
            await update.message.reply_text(f"\u274C Source {source_id} not found.")

async def addsource_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """/addsource <provider> <board_token> <Company Name> — Add a career source to monitor."""
    user_id = update.effective_user.id
    if user_id != settings.ADMIN_TELEGRAM_ID:
        return
    
    args = context.args
    if not args or len(args) < 3:
        await update.message.reply_text(
            "<b>Usage:</b> /addsource <provider> <board_token> <Company Name>\n\n"
            "<b>Providers:</b> GREENHOUSE, LEVER, ASHBY, WORKDAY, SMARTRECRUITERS, AMAZON, APPLE, GOOGLE\n\n"
            "<b>Examples:</b>\n"
            "<code>/addsource GREENHOUSE gatherai Gather AI</code>\n"
            "<code>/addsource LEVER notion Notion</code>\n"
            "<code>/addsource ASHBY linear Linear</code>\n"
            "<code>/addsource SMARTRECRUITERS Swiggy Swiggy</code>\n"
            "<code>/addsource WORKDAY accenture.wd103/AccentureCareers Accenture</code>\n"
            "<code>/addsource AMAZON software-development/IND Amazon India</code>\n"
            "<code>/addsource APPLE software/india-INDC Apple India</code>\n"
            "<code>/addsource GOOGLE software/India Google India</code>",
            parse_mode="HTML"
        )
        return
    
    provider = args[0].upper()
    if provider not in ("GREENHOUSE", "LEVER", "ASHBY", "WORKDAY", "SMARTRECRUITERS", "AMAZON", "APPLE", "GOOGLE"):
        await update.message.reply_text(f"❌ Unknown provider: <code>{provider}</code>. Use GREENHOUSE, LEVER, ASHBY, WORKDAY, SMARTRECRUITERS, AMAZON, APPLE, or GOOGLE.", parse_mode="HTML")
        return
    
    board_token = args[1].strip()
    company_name = " ".join(args[2:])
    
    from db.career_sources import add_career_source
    new_id = await add_career_source(company_name, provider, board_token)
    await update.message.reply_text(
        f"✅ <b>Source added!</b>\n\n"
        f"<b>ID:</b> {new_id}\n"
        f"<b>Company:</b> {company_name}\n"
        f"<b>Provider:</b> {provider}\n"
        f"<b>Token:</b> <code>{board_token}</code>\n\n"
        f"Use /listsources to verify, or /syncnow to test immediately.",
        parse_mode="HTML"
    )
    logger.info(f"Admin added career source: {company_name} ({provider}/{board_token})")



async def bulkadd_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """/bulkadd <list of sources> - Bulk add up to 50 sources at once.
    Format per line: PROVIDER board_token Company Name
    """
    user_id = update.effective_user.id
    if user_id != settings.ADMIN_TELEGRAM_ID:
        return
        
    text = update.message.text
    # Remove the command itself
    lines = text.split("\n")[1:]
    
    if not lines or len(lines) == 0:
        await update.message.reply_text(
            "<b>Usage:</b> /bulkadd\n"
            "GREENHOUSE doordash DoorDash\n"
            "LEVER notion Notion\n"
            "ASHBY linear Linear\n"
            "WORKDAY fnz.wd3/fnz_careers FNZ\n\n"
            "<i>(Paste up to 50 lines at once)</i>",
            parse_mode="HTML"
        )
        return
        
    if len(lines) > 50:
        await update.message.reply_text("?O Please submit a maximum of 50 companies at a time to avoid rate limits.")
        return

    from db.career_sources import add_career_source, source_already_exists
    
    success_count = 0
    skipped_count = 0
    errors = []
    
    msg = await update.message.reply_text("⏳ Processing bulk add...")
    
    for i, line in enumerate(lines):
        parts = line.strip().split()
        if not parts:
            continue
            
        if len(parts) < 3:
            errors.append(f"Line {i+1}: Invalid format -> {line[:20]}")
            continue
            
        provider = parts[0].upper()
        if provider not in ("GREENHOUSE", "LEVER", "ASHBY", "WORKDAY", "SMARTRECRUITERS", "AMAZON", "APPLE", "GOOGLE"):
            errors.append(f"Line {i+1}: Unknown provider {provider}")
            continue
            
        board_token = parts[1].strip() if provider == "WORKDAY" else parts[1].strip().lower()
        company_name = " ".join(parts[2:])
        
        try:
            if await source_already_exists(provider, board_token):
                skipped_count += 1
                continue
                
            from services.career_fetcher import verify_board_token
            is_valid = await verify_board_token(provider, board_token)
            if not is_valid:
                errors.append(f"Line {i+1}: 404 Not Found (Invalid token)")
                continue
                
            await add_career_source(company_name, provider, board_token)
            success_count += 1
        except Exception as e:
            errors.append(f"Line {i+1}: DB Error -> {str(e)[:30]}")
            
    summary = (
        f"<b>⚡ Bulk Add Complete</b>\n\n"
        f"✅ Added: {success_count}\n"
        f"⏩ Skipped (already exist): {skipped_count}\n"
        f"❌ Failed: {len(errors)}\n"
    )
    if errors:
        summary += "\n<b>Errors:</b>\n" + "\n".join(f"- {e}" for e in errors[:15])
        if len(errors) > 15:
            summary += f"\n...and {len(errors)-15} more."
            
    await msg.edit_text(summary, parse_mode="HTML")
    logger.info(f"Admin bulk added {success_count} sources ({skipped_count} skipped, {len(errors)} errors)")

async def listsources_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """/listsources — List all configured career sources."""
    user_id = update.effective_user.id
    if user_id != settings.ADMIN_TELEGRAM_ID:
        return
    
    from db.career_sources import get_all_career_sources
    sources = await get_all_career_sources()
    
    if not sources:
        await update.message.reply_text("No career sources configured yet. Use /addsource to add one.")
        return
    
    from datetime import timezone, datetime
    now = datetime.now(timezone.utc)
    
    lines = [f"<b>📡 Career Sources ({len(sources)} total)</b>\n"]
    for s in sources:
        status = "🟢" if s["is_active"] else "🔴"
        last_check = s["last_checked_at"]
        last_ok = s["last_successful_check_at"]
        err = s["last_error"]
        
        if last_check:
            mins = int((now - last_check.replace(tzinfo=timezone.utc) if last_check.tzinfo is None else (now - last_check)).total_seconds() / 60)
            check_str = f"{mins}m ago"
        else:
            check_str = "never"
        
        lines.append(
            f"{status} <b>{s['company_name']}</b> [{s['provider']}]\n"
            f"   Token: <code>{s['board_token']}</code> | ID: {s['id']}\n"
            f"   Last checked: {check_str}"
            + (f" | ⚠️ {err[:60]}" if err else "")
        )
    
    chunk = ""
    for line in lines:
        if len(chunk) + len(line) + 1 > 3800:
            await update.message.reply_text(chunk, parse_mode="HTML")
            chunk = line + "\n"
        else:
            chunk += line + "\n"
    if chunk:
        await update.message.reply_text(chunk, parse_mode="HTML")


async def syncnow_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """/syncnow [source_id] — Manually trigger a career page sync."""
    user_id = update.effective_user.id
    if user_id != settings.ADMIN_TELEGRAM_ID:
        return
    
    from datetime import timezone
    
    args = context.args
    specific_id = int(args[0]) if args and args[0].isdigit() else None
    
    msg = await update.message.reply_text("⚡ Running career sync...")
    
    if specific_id:
        from db.career_sources import get_all_career_sources
        from services.career_sync import sync_one_source
        sources = await get_all_career_sources()
        source = next((s for s in sources if s["id"] == specific_id), None)
        if not source:
            await msg.edit_text(f"❌ No source found with ID {specific_id}")
            return
        summaries = [await sync_one_source(source)]
    else:
        from services.career_sync import run_career_sync, is_career_sync_running
        if is_career_sync_running():
            await msg.edit_text("⚠️ <b>Career sync is already in progress</b> in the background right now.\n\nPlease wait for the current run to finish.", parse_mode="HTML")
            return
        summaries = await run_career_sync()
    
    if not summaries:
        await msg.edit_text("No active sources to sync or sync already in progress. Check /listsources.", parse_mode="HTML")
        return
    
    total_new = sum(s.get("new", 0) for s in summaries)
    total_errors = sum(1 for s in summaries if s.get("errors", 0) > 0)
    total_deactivated = sum(s.get("deactivated", 0) for s in summaries)
    
    lines = [f"<b>⚡ Sync Complete ({len(summaries)} sources)</b>\n"]
    
    # Only show detailed logs for sources that had new jobs, errors, or closed jobs
    for s in summaries:
        if len(summaries) > 10 and s.get("new", 0) == 0 and s.get("errors", 0) == 0 and s.get("deactivated", 0) == 0:
            continue
            
        stale_str = f" | Stale: {s['stale_dropped']}" if s.get("stale_dropped", 0) > 0 else ""
        deact_str = f" | Closed: {s['deactivated']}" if s.get("deactivated", 0) > 0 else ""
        lines.append(
            f"<b>{s['company']}</b>\n"
            f"  Fetched: {s['fetched']} | New: {s['new']} | Dupes: {s['duplicates']}{stale_str}{deact_str} | Errors: {s['errors']}"
        )
    
    total_stale = sum(s.get("stale_dropped", 0) for s in summaries)
    lines.append(f"\n🎉 <b>Total new: {total_new}</b> | ⏳ <b>Stale dropped: {total_stale}</b> | 🗑️ <b>Closed/Expired: {total_deactivated}</b>")
    if len(summaries) > 10 and total_new == 0 and total_errors == 0 and total_deactivated == 0:
        lines.append("<i>(All other sources fetched 0 new jobs without errors.)</i>")
        
    chunk = ""
    first_msg = True
    for line in lines:
        if len(chunk) + len(line) + 1 > 3800:
            if first_msg:
                await msg.edit_text(chunk, parse_mode="HTML")
                first_msg = False
            else:
                await update.message.reply_text(chunk, parse_mode="HTML")
            chunk = line + "\n"
        else:
            chunk += line + "\n"
            
    if chunk:
        if first_msg:
            await msg.edit_text(chunk, parse_mode="HTML")
        else:
            await update.message.reply_text(chunk, parse_mode="HTML")


async def backfillskills_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """/backfillskills [limit] — Admin command to re-extract and fix skills for jobs with empty skills array."""
    user_id = update.effective_user.id
    if user_id != settings.ADMIN_TELEGRAM_ID:
        return

    args = context.args
    limit = int(args[0]) if args and args[0].isdigit() else 50

    msg = await update.message.reply_text(f"🔄 Scanning and backfilling up to {limit} jobs with missing skills...")
    
    from services.career_sync import backfill_empty_skills_jobs
    repaired = await backfill_empty_skills_jobs(limit=limit)

    if repaired == 0:
        await msg.edit_text("✅ All jobs in the database already have valid skills! Nothing to backfill.")
    else:
        await msg.edit_text(f"🎉 <b>Successfully backfilled and repaired {repaired} jobs!</b>\n\nAll empty skills rows have been updated with complete AI intelligence.", parse_mode="HTML")


async def admin_pingjob(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Admin command to test instant job alert. Usage: /pingjob <user_id> <job_id>"""
    from config import settings
    user_id = update.effective_user.id
    if user_id != settings.ADMIN_TELEGRAM_ID:
        return

    args = context.args
    if len(args) != 2:
        await update.message.reply_text("Usage: /pingjob <user_id> <job_id>")
        return

    target_id, job_id = args
    try: target_id, job_id = int(target_id), int(job_id)
    except: return await update.message.reply_text("IDs must be integers")

    from db.connection import get_pool
    pool = get_pool()
    async with pool.acquire() as conn:
        job_row = await conn.fetchrow("SELECT * FROM manual_jobs WHERE id = $1", job_id)
    
    if not job_row:
        await update.message.reply_text("Job not found")
        return
        
    job = dict(job_row)
    job["is_manual"] = True
    
    from utils.messages import escape_md
    from telegram import InlineKeyboardMarkup, InlineKeyboardButton
    
    title = escape_md(job.get("title", "New Job"))
    company = escape_md(job.get("company", "Unknown"))
    location = escape_md(job.get("location") or "Remote")
    job_url = job.get("url", "")
    
    # Compute real match score and suitability if user exists in DB
    from db.users import get_user
    user_obj = await get_user(target_id)
    u_exp = 0
    if user_obj:
        from utils.messages import compute_manual_job_match
        user_dict = dict(user_obj)
        match = compute_manual_job_match(user_dict, job)
        score = match.get("score", 95)
        user_exp_raw = str(user_dict.get("experience_level", "0")).strip()
        u_map = {"0": 0, "1": 1, "2": 2, "2_plus": 3, "3_5": 4, "5_plus": 6, "5+": 6}
        u_exp = int(user_exp_raw) if user_exp_raw.isdigit() else u_map.get(user_exp_raw, 0)
    else:
        score = 95

    min_yoe = job.get("min_yoe") or 0
    max_yoe = job.get("max_yoe")
    if max_yoe and max_yoe > min_yoe:
        yoe_label = f"{min_yoe}-{max_yoe} YOE"
    elif min_yoe == 0:
        yoe_label = "0-2 YOE"
    else:
        yoe_label = f"{min_yoe}+ YOE"

    if user_obj:
        if u_exp >= min_yoe and score >= 50:
            suitability_escaped = escape_md(f"Suitable for your profile ({yoe_label})")
            suitability_line = f"🟢 *{suitability_escaped}*"
        elif min_yoe - u_exp <= 1 and score >= 50:
            suitability_escaped = escape_md(f"Reach Opportunity ({yoe_label})")
            suitability_line = f"🟡 *{suitability_escaped}*"
        else:
            suitability_escaped = escape_md(f"Requires {yoe_label} (Experience Gap)")
            suitability_line = f"🔴 *{suitability_escaped}*"
    else:
        suitability_escaped = escape_md(f"Requires {yoe_label}")
        suitability_line = f"ℹ️ *{suitability_escaped}*"

    role_category = job.get("role_category") or "Software Engineering"
    role_cat_escaped = escape_md(role_category)

    raw_loc = (job.get("location") or "").strip()
    workplace = (job.get("workplace_type") or "").strip().title()
    if workplace.lower() in ("on-site", "onsite", "in-office"):
        workplace = "On-site"
    elif workplace.lower() in ("remote", "wfh"):
        workplace = "Remote"
    elif workplace.lower() in ("hybrid",):
        workplace = "Hybrid"

    if not raw_loc:
        formatted_loc = "Remote" if workplace == "Remote" else ("Remote / Global" if not workplace else f"Global ({workplace})")
    elif raw_loc.lower() in ("remote", "remote - us", "remote - global", "remote - india"):
        formatted_loc = "Remote"
    else:
        if any(w in raw_loc.lower() for w in ("(remote)", "(hybrid)", "(on-site)", "(onsite)")):
            formatted_loc = raw_loc
        elif workplace in ("Remote", "Hybrid", "On-site"):
            formatted_loc = f"{raw_loc} ({workplace})"
        else:
            formatted_loc = raw_loc

    location_escaped = escape_md(formatted_loc)

    salary = job.get("salary")
    salary_line = ""
    if salary and str(salary).strip().lower() not in ("not disclosed", "none", "null", "not specified", ""):
        salary_line = f"💰 {escape_md(str(salary).strip())}\n"

    skills_list = job.get("skills") or []
    skills_line = ""
    if skills_list:
        top_skills = [str(s).strip() for s in skills_list[:5] if str(s).strip()]
        if top_skills:
            skills_line = f"🛠️ *Key Skills:* {escape_md(', '.join(top_skills))}\n"

    posted = job.get("posted_at")
    if posted:
        from datetime import datetime, timezone
        if hasattr(posted, "tzinfo") and posted.tzinfo is None:
            posted = posted.replace(tzinfo=timezone.utc)
        mins_ago = int((datetime.now(timezone.utc) - posted).total_seconds() / 60)
        if mins_ago < 0:
            mins_ago = 0
        if mins_ago < 60:
            freshness = f"{mins_ago} min ago" if mins_ago > 0 else "just now"
        elif mins_ago < 1440:
            freshness = f"{mins_ago // 60}h ago"
        else:
            freshness = f"{mins_ago // 1440}d ago"
    else:
        freshness = "just now"

    msg = (
        f"🚨 *NEW JOB ALERT*\n\n"
        f"*{title}* @ *{company}*\n"
        f"{suitability_line}\n"
        f"💡 *Role Category:* {role_cat_escaped}\n"
        f"📍 {location_escaped}\n"
        f"{salary_line}"
        f"{skills_line}"
        f"🎯 *{score}% Match*\n\n"
        f"⚡ Direct from company careers\n"
        f"🕐 Posted {escape_md(freshness)}"
    )

    from utils.helpers import get_base_url
    base = get_base_url()
    if base and target_id:
        apply_btn_url = f"{base}/r/{job_id}?uid={target_id}&src=instant_alert"
    else:
        apply_btn_url = job_url or "https://t.me/FroncyJobsBot"

    kb = InlineKeyboardMarkup([
        [
            InlineKeyboardButton("🔗 Apply Now", url=apply_btn_url),
            InlineKeyboardButton("⏳ Remind Me", callback_data=f"remind_manual_{job_id}"),
            # InlineKeyboardButton("👤 Request HR Details", callback_data=f"req_hr_alert_{job_id}"),
        ],
    ])
    
    try:
        await context.bot.send_message(
            chat_id=target_id,
            text=msg,
            parse_mode="MarkdownV2",
            reply_markup=kb,
            disable_web_page_preview=True
        )
        from db.tracker import log_instant_alert_sent
        await log_instant_alert_sent(target_id, job_id)
        await update.message.reply_text("Pinged successfully!")
    except Exception as e:
        await update.message.reply_text(f"Error pinging: {e}")

async def completerequest_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """/completerequest <req_id> <message to user> - Complete a manual request."""
    user_id = update.effective_user.id
    if user_id != settings.ADMIN_TELEGRAM_ID:
        return

    args = context.args
    if not args or len(args) < 2:
        await update.message.reply_text(
            "<b>Usage:</b> /completerequest &lt;req_id&gt; &lt;message to user...&gt;\n\n"
            "<b>Example:</b>\n"
            "<code>/completerequest 1 Here is the hiring manager: John Doe (john@okta.com)</code>",
            parse_mode="HTML"
        )
        return

    try:
        req_id = int(args[0])
    except ValueError:
        await update.message.reply_text("❌ Request ID must be a number.")
        return

    # Extract message preserving newlines
    # e.g. "/completerequest 123 \nHello\nWorld" -> "\nHello\nWorld"
    import re
    match_text = re.search(r'^/completerequest\s+\d+\s+(.*)$', update.message.text, re.DOTALL | re.IGNORECASE)
    reply_text = match_text.group(1).strip() if match_text else " ".join(args[1:])
    
    from db.connection import get_pool
    pool = get_pool()
    async with pool.acquire() as conn:
        req = await conn.fetchrow("SELECT user_id, request_type, job_id FROM manual_requests WHERE id = $1", req_id)
        if not req:
            await update.message.reply_text(f"❌ Could not find request #{req_id}.")
            return

        target_user_id = req["user_id"]
        req_type = req["request_type"]
        job_id = req["job_id"]
        
        # Parse comma-separated HR details intelligently
        parsed_hr_text = reply_text
        if req_type == "HR_CONTACT":
            parts = [p.strip() for p in reply_text.split(",")]
            formatted_lines = []
            for p in parts:
                if not p: continue
                if "linkedin.com" in p.lower():
                    formatted_lines.append(f"Linkedin: {p}")
                elif "@" in p:
                    formatted_lines.append(f"Email: {p}")
                else:
                    formatted_lines.append(f"Contact: {p}")
            if formatted_lines:
                parsed_hr_text = "\n".join(formatted_lines)
                
        from db.manual_requests import complete_request
        success = await complete_request(req_id, admin_reply=parsed_hr_text)
        if not success:
            await update.message.reply_text("❌ Failed to update request status in DB. Still sending message.")
            
        # Fetch user and job if applicable
        bot_id = context.bot_data.get("bot_id", 1)
        target_user = await conn.fetchrow("SELECT * FROM users WHERE telegram_id = $1 AND bot_id = $2", target_user_id, bot_id)
        job = None
        if req_type == "HR_CONTACT" and job_id:
            job = await conn.fetchrow("SELECT * FROM manual_jobs WHERE id = $1", job_id)

    try:
        from bot_registry import get_app_for_bot_id, get_primary_app
        bot_id_to_use = target_user["bot_id"] if target_user and "bot_id" in target_user else 1
        target_app = get_app_for_bot_id(bot_id_to_use) or get_primary_app()
        bot_name = target_app.bot.first_name if target_app else "Froncy"
        
        target_user_dict = dict(target_user) if target_user else {}
        from utils.helpers import get_effective_plan
        plan = get_effective_plan(target_user_dict)
        
        if req_type == "HR_CONTACT" and job:
            job_dict = dict(job)
            job_dict["is_manual"] = True
            from utils.messages import compute_manual_job_match, job_detail_message
            # We add match to job_dict so job_detail_message uses it
            match = compute_manual_job_match(target_user_dict, job_dict)
            job_dict["match"] = match
            base_msg = job_detail_message(job_dict, plan, target_user_dict)
            
            from utils.messages import escape_md
            safe_reply_text = escape_md(parsed_hr_text)
            hr_block = f"👔 *HR Contact Details*\n{safe_reply_text}\n\n"
            
            divider = "─" * 18 + "\nWhat would you like to do?"
            if divider in base_msg:
                final_msg = base_msg.replace(divider, hr_block + divider)
            else:
                final_msg = f"{base_msg}\n\n{hr_block.strip()}" 
            
            from utils.keyboards import job_detail_keyboard
            kb = job_detail_keyboard(
                job_dict, plan=plan, score=match.get("score", 0), 
                user_id=target_user_id, hr_granted=True
            )
            
            await target_app.bot.send_message(
                chat_id=target_user_id,
                text=final_msg,
                parse_mode="MarkdownV2",
                reply_markup=kb,
                disable_web_page_preview=True
            )
        else:
            title = "👔 *HR Contact Details*" if req_type == "HR_CONTACT" else "📄 *Resume Review Feedback*"
            
            await target_app.bot.send_message(
                chat_id=target_user_id,
                text=f"{title}\n\n{escape_md(parsed_hr_text)}",
                parse_mode="MarkdownV2"
            )
            
        await update.message.reply_text(f"✅ Request #{req_id} marked as complete! Message sent to user <code>{target_user_id}</code>.", parse_mode="HTML")
    except Exception as e:
        await update.message.reply_text(f"❌ Failed to send message to user: {e}")

async def pending_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """/pending - View all pending HR and Resume requests."""
    user_id = update.effective_user.id
    if user_id != settings.ADMIN_TELEGRAM_ID:
        return

    from db.manual_requests import get_pending_requests
    from db.users import get_user
    from db.manual_jobs import get_manual_job_by_id

    # bot_id is 1 for primary but requests could come from any bot
    
    requests = await get_pending_requests()
    
    if not requests:
        await update.message.reply_text(
            "✅ <b>All caught up!</b>\n\nThere are no pending HR or Resume Review requests.",
            parse_mode="HTML"
        )
        return

    lines = [f"📋 <b>Pending Requests ({len(requests)})</b>\n"]
    
    for req in requests:
        req_id = req["id"]
        req_type = req["request_type"]
        uid = req["user_id"]
        job_id = req["job_id"]
        notes = req["notes"] or ""
        date = req["created_at"].strftime("%Y-%m-%d %H:%M")
        
        icon = "👔" if req_type == "HR_CONTACT" else "📄"
        type_str = "HR Contact" if req_type == "HR_CONTACT" else "Resume Review"
        
        line = f"\n{icon} <b>#{req_id} ({type_str})</b>\n"
        line += f"👤 User: <code>{uid}</code>\n"
        line += f"🕒 {date}"
        if notes:
            line += f" | <i>{notes}</i>"
        line += "\n"
        
        if req_type == "HR_CONTACT" and job_id:
            job = await get_manual_job_by_id(job_id)
            if job:
                job_url = job.get('url', '')
                line += f"💼 Job: {job['title']} @ {job['company']}\n🔗 <a href='{job_url}'>Link</a>\n"
            else:
                line += f"💼 Job ID: {job_id} (Not found)\n"
                
        line += f"✅ <b>Action:</b> <code>/completerequest {req_id}"
        if req_type == "HR_CONTACT":
            line += " https://linkedin.com, email@co.com</code>\n" + f"🔄 <b>Refund:</b> <code>/refundrequest {req_id} No public HR details available.</code>"
        else:
            line += " Done</code>\n" + f"🔄 <b>Refund:</b> <code>/refundrequest {req_id} Resume is unreadable.</code>"
            
        lines.append(line)
        
    # Send in chunks if too long, chunking by line to avoid breaking HTML tags
    current_chunk = ""
    for line in lines:
        if len(current_chunk) + len(line) > 3800:
            await update.message.reply_text(current_chunk, parse_mode="HTML", disable_web_page_preview=True)
            current_chunk = line + "\n"
        else:
            current_chunk += line + "\n"
            
    if current_chunk.strip():
        await update.message.reply_text(current_chunk, parse_mode="HTML", disable_web_page_preview=True)

async def masstrial_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """/masstrial <days> [message] - Grant a trial to all free users.
    If message is omitted or set to 'silent', grants the trial silently without broadcasting to users."""
    user_id = update.effective_user.id
    if user_id != settings.ADMIN_TELEGRAM_ID:
        return

    if not context.args or len(context.args) < 1:
        await update.message.reply_text(
            "⚠️ <b>Usage:</b>\n"
            "• <b>Silent (no message to users):</b> <code>/masstrial &lt;days&gt;</code>\n"
            "• <b>With Announcement:</b> <code>/masstrial &lt;days&gt; &lt;message&gt;</code>\n\n"
            "<b>Examples:</b>\n"
            "<code>/masstrial 7</code> (Quietly grants 7-day trial to all free users)\n"
            "<code>/masstrial 7 silent</code> (Explicit silent mode)\n"
            "<code>/masstrial 3 🎉 Happy Navratri! Enjoy 3 days of Pro for free!</code>",
            parse_mode="HTML"
        )
        return

    try:
        days = int(context.args[0])
        if days <= 0 or days > 365:
            await update.message.reply_text("❌ Days must be between 1 and 365.")
            return
    except ValueError:
        await update.message.reply_text("❌ Days must be a number.")
        return

    # Check for silent mode
    is_silent = False
    if len(context.args) == 1:
        is_silent = True
    else:
        first_arg = context.args[1].strip().lower()
        if first_arg in ("silent", "--silent", "-s", "quiet", "none", "noannounce", "false"):
            is_silent = True

    message = " ".join(context.args[1:]) if not is_silent else None
    bot_id = context.bot_data.get('bot_id', 1)

    from db.connection import get_pool
    pool = get_pool()
    
    # 1. Fetch eligible users (non-paying users: free users + trial users)
    async with pool.acquire() as conn:
        users = await conn.fetch(
            """
            SELECT telegram_id 
            FROM users 
            WHERE bot_id = $1 
              AND is_onboarded = TRUE 
              AND (is_deleted IS NULL OR is_deleted = FALSE)
              AND (
                  plan NOT IN ('pro', 'proplus', 'premium')
                  OR is_trial = TRUE
              )
            """,
            bot_id
        )
        
        if not users:
            await update.message.reply_text("❌ No eligible free users found.")
            return

        # 2. Update their plan to trial (no free HR or resume review credits)
        await conn.execute(
            f"""
            UPDATE users 
            SET plan = 'trial',
                is_trial = TRUE,
                trial_expires_at = NOW() + INTERVAL '{days} days',
                updated_at = NOW()
            WHERE bot_id = $1 
              AND is_onboarded = TRUE 
              AND (is_deleted IS NULL OR is_deleted = FALSE)
              AND (
                  plan NOT IN ('pro', 'proplus', 'premium')
                  OR is_trial = TRUE
              )
            """,
            bot_id
        )

    if is_silent:
        await update.message.reply_text(
            f"🤫 <b>Silent Mass Trial Activated!</b>\n\n"
            f"✅ Granted a <b>{days}-day Pro Trial</b> to <b>{len(users)}</b> users.\n"
            f"🔒 <b>0 messages sent to users.</b>\n"
            f"⚡ These users will now automatically receive instant career-page alerts whenever new matching jobs are detected.",
            parse_mode="HTML"
        )
        logger.info(f"Admin applied silent mass trial: {days} days to {len(users)} users (bot_id={bot_id})")
        return

    await update.message.reply_text(f"✅ Upgraded {len(users)} users to {days}-day Trial! Now sending messages...")

    # 3. Broadcast the message
    import asyncio
    from telegram.error import TelegramError
    
    sent = 0
    failed = 0
    for u in users:
        try:
            await context.bot.send_message(
                chat_id=u["telegram_id"],
                text=message + "\n\n<i>✨ Use /menu to see your active trial!</i>",
                parse_mode="HTML"
            )
            sent += 1
        except TelegramError:
            failed += 1
        await asyncio.sleep(0.05)  # Respect rate limits

    await update.message.reply_text(f"🎉 <b>Mass Trial Complete</b>\n\nSent: {sent}\nFailed: {failed}", parse_mode="HTML")

async def refundrequest_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """/refundrequest <req_id> <reason> - Cancel a request and refund the user a credit."""
    user_id = update.effective_user.id
    if user_id != settings.ADMIN_TELEGRAM_ID:
        return

    if not context.args or len(context.args) < 2:
        await update.message.reply_text(
            "⚠️ <b>Usage:</b> /refundrequest &lt;req_id&gt; &lt;reason&gt;\n"
            "Example: <code>/refundrequest 15 No HR details publicly available for this startup.</code>",
            parse_mode="HTML"
        )
        return

    try:
        req_id = int(context.args[0])
    except ValueError:
        await update.message.reply_text("❌ Request ID must be a number.")
        return

    reason = " ".join(context.args[1:])
    
    from db.manual_requests import refund_request
    from db.connection import get_pool
    
    req = await refund_request(req_id, reason)
    if not req:
        await update.message.reply_text(f"❌ Could not find or refund request #{req_id}.")
        return
        
    req_type = req["request_type"]
    target_user_id = req["user_id"]
    job_id = req.get("job_id")
    
    # Refund the credit
    pool = get_pool()
    async with pool.acquire() as conn:
        if req_type == "HR_CONTACT":
            await conn.execute("UPDATE users SET hr_requests_left = COALESCE(hr_requests_left, 0) + 1 WHERE telegram_id = $1", target_user_id)
            credit_name = "HR Contact"
        else:
            await conn.execute("UPDATE users SET resume_reviews_left = COALESCE(resume_reviews_left, 0) + 1 WHERE telegram_id = $1", target_user_id)
            credit_name = "Resume Review"
            
    # Try to notify the user
    try:
        from bot_registry import get_app_for_token
        # Just use the context bot to send the message
        job_info = ""
        if job_id:
            from db.manual_jobs import get_manual_job_by_id
            job = await get_manual_job_by_id(job_id)
            if job:
                job_info = f" for <b>{job['title']} @ {job['company']}</b>"
                
        await context.bot.send_message(
            chat_id=target_user_id,
            text=(
                f"⚠️ <b>{credit_name} Request Cancelled</b>\n\n"
                f"We couldn't fulfill your request{job_info} because:\n"
                f"<i>\"{reason}\"</i>\n\n"
                f"✅ <b>Don't worry!</b> Your {credit_name} credit has been refunded to your account balance. "
                "You can use it on any other job!"
            ),
            parse_mode="HTML"
        )
        msg = f"✅ <b>Refunded request #{req_id}</b> and credited {target_user_id} with 1 {credit_name} credit.\nNotified user successfully."
    except Exception as e:
        msg = f"✅ <b>Refunded request #{req_id}</b> and credited user.\n⚠️ <b>Failed to notify user:</b> {e}"
        
    await update.message.reply_text(msg, parse_mode="HTML")


# ──────────────────────────────────────────────
# 24-Hour Active Jobs Dashboard (Admin Only)
# ──────────────────────────────────────────────

async def build_jobdashboard_content() -> tuple[str, telegram.InlineKeyboardMarkup]:
    """Fetch 24h job ingestion metrics and construct the dashboard text + keyboard."""
    from datetime import datetime, timezone, timedelta
    from telegram import InlineKeyboardMarkup, InlineKeyboardButton
    from db.connection import get_pool
    from utils.constants import ROLE_KEYWORDS
    import html

    pool = get_pool()
    async with pool.acquire() as conn:
        stats = await conn.fetchrow("""
            SELECT 
                COUNT(*) as published_24h,
                COUNT(*) FILTER (WHERE min_yoe = 0) as yoe_0,
                COUNT(*) FILTER (WHERE min_yoe >= 1) as yoe_1_plus,
                COUNT(*) FILTER (WHERE min_yoe >= 2) as yoe_2_plus,
                COUNT(*) FILTER (WHERE min_yoe >= 3) as yoe_3_plus,
                COUNT(*) FILTER (WHERE min_yoe >= 4) as yoe_4_plus,
                COUNT(*) FILTER (WHERE min_yoe >= 5) as yoe_5_plus,
                COUNT(*) FILTER (WHERE min_yoe = 1) as yoe_1_exact,
                COUNT(*) FILTER (WHERE min_yoe = 2) as yoe_2_exact,
                COUNT(*) FILTER (WHERE min_yoe = 3) as yoe_3_exact,
                COUNT(*) FILTER (WHERE min_yoe = 4) as yoe_4_exact,
                COUNT(*) FILTER (WHERE title ILIKE '%senior%' OR title ~* '\\m(sr\\.?|senior)\\M') as senior_roles,
                COUNT(DISTINCT company) as unique_companies
            FROM manual_jobs
            WHERE is_active = TRUE 
              AND posted_at >= NOW() - INTERVAL '24 hours'
        """)

        active_total = await conn.fetchval("SELECT COUNT(*) FROM manual_jobs WHERE is_active = TRUE")
        active_sources = await conn.fetchval("SELECT COUNT(*) FROM career_sources WHERE is_active = TRUE")

        jobs = await conn.fetch("""
            SELECT title, skills, company, min_yoe, posted_at
            FROM manual_jobs
            WHERE is_active = TRUE 
              AND posted_at >= NOW() - INTERVAL '24 hours'
            ORDER BY posted_at DESC
        """)

    role_counts = {r: 0 for r in ROLE_KEYWORDS if r != "other"}
    company_counts = {}
    for j in jobs:
        t = (j["title"] or "").lower()
        s = [x.lower() for x in (j["skills"] or [])]
        for r, kws in ROLE_KEYWORDS.items():
            if r == "other":
                continue
            if any(kw in t or any(kw in skill for skill in s) for kw in kws):
                role_counts[r] += 1
        c = j["company"] or "Unknown"
        company_counts[c] = company_counts.get(c, 0) + 1

    top_companies = sorted(company_counts.items(), key=lambda x: x[1], reverse=True)[:5]

    published_24h = (stats["published_24h"] if stats else 0) or 0
    yoe_0 = (stats["yoe_0"] if stats else 0) or 0
    senior_roles = (stats["senior_roles"] if stats else 0) or 0
    non_senior = max(0, published_24h - senior_roles)
    pct_0 = round((yoe_0 / published_24h * 100), 1) if published_24h else 0
    senior_pct = round((senior_roles / published_24h * 100), 1) if published_24h else 0
    non_senior_pct = round((non_senior / published_24h * 100), 1) if published_24h else 0

    now_ist = (datetime.now(timezone.utc) + timedelta(hours=5, minutes=30)).strftime("%d %b %Y, %I:%M %p")

    top_comp_str = "\n".join([
        f"  • {html.escape(comp)}: <b>{cnt}</b> jobs" for comp, cnt in top_companies
    ]) if top_companies else "  <i>No companies posted in last 24h</i>"

    latest_jobs = jobs[:5]
    latest_jobs_str = "\n".join([
        f"  • <b>{html.escape(j['title'])}</b> @ {html.escape(j['company'])} ({j['min_yoe']} YOE)" for j in latest_jobs
    ]) if latest_jobs else "  <i>No jobs published in the last 24h</i>"

    msg = (
        "📊 <b>24-Hour Published Jobs Dashboard</b>\n"
        f"<i>Last updated: {now_ist} IST</i>\n"
        "━━━━━━━━━━━━━━━━━━━━\n\n"
        "📈 <b>Overview (Published Last 24 Hours)</b>\n"
        f"• ⚡ <b>Published by Employers (24h):</b> <b>{published_24h}</b>\n"
        f"• 🏢 <b>Active Hiring Companies:</b> <b>{stats['unique_companies'] if stats else 0}</b>\n"
        f"• 📡 <b>Active Sources Monitored:</b> <b>{active_sources or 0}</b>\n"
        f"• 🗄️ <b>Total Active Jobs in DB:</b> <b>{active_total or 0}</b>\n\n"
        "🎯 <b>Experience Breakdown (Last 24h Published)</b>\n"
        f"• 👶 <b>0 YOE (Fresher / Entry):</b> <b>{yoe_0}</b> ({pct_0}%)\n"
        f"• 🌱 <b>1+ YOE:</b> <b>{(stats['yoe_1_plus'] if stats else 0) or 0}</b>\n"
        f"• 🌿 <b>2+ YOE:</b> <b>{(stats['yoe_2_plus'] if stats else 0) or 0}</b>\n"
        f"• 🚀 <b>3+ YOE:</b> <b>{(stats['yoe_3_plus'] if stats else 0) or 0}</b>\n"
        f"• 💼 <b>4+ YOE:</b> <b>{(stats['yoe_4_plus'] if stats else 0) or 0}</b>\n"
        f"• 👑 <b>5+ YOE:</b> <b>{(stats['yoe_5_plus'] if stats else 0) or 0}</b>\n\n"
        "<i>Discrete Buckets:</i>\n"
        f"<code>0 YOE: {yoe_0} | 1 YOE: {(stats['yoe_1_exact'] if stats else 0) or 0} | 2 YOE: {(stats['yoe_2_exact'] if stats else 0) or 0} | 3 YOE: {(stats['yoe_3_exact'] if stats else 0) or 0} | 4 YOE: {(stats['yoe_4_exact'] if stats else 0) or 0} | 5+ YOE: {(stats['yoe_5_plus'] if stats else 0) or 0}</code>\n\n"
        "👔 <b>Seniority Analysis</b>\n"
        f"• 💎 <b>Senior Roles:</b> <b>{senior_roles}</b> ({senior_pct}%)\n"
        "  <i>(Job titles containing 'Senior' or 'Sr.')</i>\n"
        f"• ⚡ <b>Junior / Mid / Other:</b> <b>{non_senior}</b> ({non_senior_pct}%)\n\n"
        "🧭 <b>Desired Role Streams (Last 24h Published)</b>\n"
        f"• 🌐 Frontend: <b>{role_counts.get('frontend', 0)}</b>\n"
        f"• ⚙️ Backend: <b>{role_counts.get('backend', 0)}</b>\n"
        f"• ⚡ Fullstack: <b>{role_counts.get('fullstack', 0)}</b>\n"
        f"• ☁️ DevOps / Cloud: <b>{role_counts.get('devops', 0)}</b>\n"
        f"• 📱 Mobile: <b>{role_counts.get('mobile', 0)}</b>\n"
        f"• 📊 Data / AI / ML: <b>{role_counts.get('data', 0)}</b>\n\n"
        "🏢 <b>Top Companies Posting Jobs (24h)</b>\n"
        f"{top_comp_str}\n\n"
        "🕒 <b>Latest Published Jobs</b>\n"
        f"{latest_jobs_str}"
    )

    kb = InlineKeyboardMarkup([
        [InlineKeyboardButton("🔄 Refresh Dashboard", callback_data="admin_refresh_jobdashboard")]
    ])
    return msg, kb


async def jobdashboard_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """/jobdashboard or /jobstats — Admin Dashboard for active jobs added in the last 24h."""
    user_id = update.effective_user.id
    if user_id != settings.ADMIN_TELEGRAM_ID:
        return

    msg, kb = await build_jobdashboard_content()
    await update.message.reply_text(msg, parse_mode="HTML", reply_markup=kb, disable_web_page_preview=True)


async def jobdashboard_callback(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Handle 🔄 Refresh Dashboard inline button."""
    query = update.callback_query
    if update.effective_user.id != settings.ADMIN_TELEGRAM_ID:
        await query.answer("Unauthorized", show_alert=True)
        return

    await query.answer("Refreshing dashboard...")
    msg, kb = await build_jobdashboard_content()
    try:
        await query.edit_message_text(msg, parse_mode="HTML", reply_markup=kb, disable_web_page_preview=True)
    except Exception:
        pass


async def genpost_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """/genpost [frontend|backend|devops|data|fullstack|mobile|mixed] [morning|evening] — Manually generate a niche LinkedIn post."""
    user_id = update.effective_user.id
    if user_id != settings.ADMIN_TELEGRAM_ID:
        return

    slot = "morning"
    stream = None

    if context.args:
        for arg in context.args:
            arg_low = arg.lower()
            if arg_low in ("evening", "night", "pm", "6pm"):
                slot = "evening"
            elif arg_low in ("morning", "am", "9am"):
                slot = "morning"
            elif arg_low in ("frontend", "backend", "devops", "data", "ml", "ai", "fullstack", "mobile", "mixed"):
                if arg_low in ("ml", "ai"):
                    stream = "data"
                else:
                    stream = arg_low

    status_msg = await update.message.reply_text("⚡ Generating your viral LinkedIn post from active career-page jobs...")

    try:
        from services.linkedin_post_generator import generate_linkedin_post
        post_data = await generate_linkedin_post(slot=slot, stream=stream)

        if "error" in post_data:
            await status_msg.edit_text(f"❌ <b>Error:</b> {html.escape(post_data['error'])}", parse_mode="HTML")
            return

        slot_title = "Morning Drop (9:00 AM style)" if slot == "morning" else "Evening Drop (6:00 PM style)"
        stream_name = post_data.get("stream_name", "Tech")
        companies_str = ", ".join(filter(None, post_data.get("companies", [])))

        await status_msg.edit_text(
            f"📢 <b>LinkedIn Viral Post Ready! ({slot_title})</b>\n\n"
            f"🎯 <b>Niche Stream:</b> <b>{stream_name}</b>\n"
            f"🏢 <b>Featured Companies:</b> {html.escape(companies_str)}\n\n"
            f"👇 <b>1. Copy and paste the post text below on LinkedIn:</b>",
            parse_mode="HTML"
        )

        # Send post body
        await update.message.reply_text(
            post_data["post_text"],
            disable_web_page_preview=True
        )

        # Send first comment
        await update.message.reply_text(
            "💬 <b>2. Copy and paste this as the FIRST COMMENT on your post:</b>\n"
            "<i>(This bypasses LinkedIn's link penalty and gives readers a direct 1-tap link!)</i>",
            parse_mode="HTML"
        )

        await update.message.reply_text(
            post_data["first_comment"],
            disable_web_page_preview=True
        )

    except Exception as e:
        logger.error(f"Error in genpost_command: {e}")
        await status_msg.edit_text(f"❌ <b>Failed to generate post:</b> {html.escape(str(e))}", parse_mode="HTML")


async def pitchjob_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """
    Admin command to find the 2 highest matching, fresh active jobs for LinkedIn pitch.
    Usage:
        /pitchjob <role> | <yoe> | <stack>
        /findjob <role> | <yoe> | <stack>
    Example:
        /pitchjob MERN | 0 | React, Node
        /pitchjob Backend | 2 | Python, Django
    """
    from config import settings
    user_id = update.effective_user.id
    if user_id != settings.ADMIN_TELEGRAM_ID:
        return

    raw_args = " ".join(context.args).strip()
    if not raw_args:
        await update.message.reply_text(
            "ℹ️ <b>Usage:</b> <code>/pitchjob &lt;role&gt; | &lt;yoe&gt; | &lt;tech stack&gt;</code>\n\n"
            "<b>Examples:</b>\n"
            "• <code>/pitchjob MERN | 0 | React, Node</code>\n"
            "• <code>/pitchjob Frontend | 1 | React, TypeScript</code>\n"
            "• <code>/pitchjob Backend | 2 | Python, Django</code>\n"
            "• <code>/pitchjob SDE-1 | 0 | Java</code>",
            parse_mode="HTML"
        )
        return

    import re
    import html
    from db.connection import get_pool

    role = ""
    yoe = 0
    stack_keywords = []

    if "|" in raw_args:
        parts = [p.strip() for p in raw_args.split("|")]
        role = parts[0]
        if len(parts) > 1:
            m = re.search(r"\d+", parts[1])
            yoe = int(m.group(0)) if m else 0
        if len(parts) > 2:
            stack_keywords = [s.strip().lower() for s in re.split(r"[,/ ]+", parts[2]) if s.strip()]
    elif "," in raw_args:
        parts = [p.strip() for p in raw_args.split(",")]
        role = parts[0]
        if len(parts) > 1:
            m = re.search(r"\d+", parts[1])
            yoe = int(m.group(0)) if m else 0
        if len(parts) > 2:
            stack_keywords = [s.strip().lower() for s in parts[2:] if s.strip()]
    else:
        tokens = raw_args.split()
        role_tokens = []
        for t in tokens:
            if t.isdigit() and not yoe:
                yoe = int(t)
            else:
                role_tokens.append(t)
        role = " ".join(role_tokens)
        stack_keywords = [t.lower() for t in role_tokens]

    pool = get_pool()
    async with pool.acquire() as conn:
        # Search active jobs matching YOE ceiling (yoe + 1 to include close matches)
        sql = """
            SELECT id, title, company, url, location, min_yoe, max_yoe, skills, role_category, posted_at, is_fresher_friendly
            FROM manual_jobs
            WHERE is_active = true
              AND (min_yoe IS NULL OR min_yoe <= $1)
            ORDER BY posted_at DESC NULLS LAST, id DESC
            LIMIT 120;
        """
        rows = await conn.fetch(sql, yoe + 1)

    if not rows:
        await update.message.reply_text(f"❌ No active jobs found matching experience ≤ {yoe} YOE.")
        return

    role_terms = [r.strip().lower() for r in re.split(r"[,/ ]+", role) if len(r.strip()) > 1]

    scored_jobs = []
    for r in rows:
        title_lower = (r["title"] or "").lower()
        cat_lower = (r["role_category"] or "").lower()
        skills_list = [s.lower() for s in (r["skills"] or [])]

        score = 0
        # Title & Category matching
        for term in role_terms:
            if term in title_lower:
                score += 40
            elif term in cat_lower:
                score += 20

        # Skill matching
        for s in stack_keywords:
            if any(s in skill for skill in skills_list):
                score += 25
            elif s in title_lower:
                score += 15

        # YOE alignment
        min_y = r["min_yoe"] or 0
        max_y = r["max_yoe"] or (min_y + 3)
        if min_y <= yoe <= max_y:
            score += 25
        elif yoe == 0 and r["is_fresher_friendly"]:
            score += 25

        if score > 0:
            scored_jobs.append((score, r))

    # If no weighted match, fallback to the freshest active jobs within YOE
    if not scored_jobs:
        scored_jobs = [(10, r) for r in rows[:2]]

    scored_jobs.sort(key=lambda x: (x[0], x[1]["posted_at"] or ""), reverse=True)
    top_matches = [j for _, j in scored_jobs[:2]]

    header_text = (
        f"🎯 <b>Found {len(top_matches)} Fresh Roles for Pitch</b>\n"
        f"👤 Target: <b>{html.escape(role or 'Any')}</b> | <b>{yoe} YOE</b>"
    )
    if stack_keywords:
        header_text += f" | Stack: <code>{html.escape(', '.join(stack_keywords))}</code>"
    header_text += "\n\n<i>Tap the code box below to 1-click copy directly into your LinkedIn DM:</i>"

    await update.message.reply_text(header_text, parse_mode="HTML")

    for idx, job in enumerate(top_matches, 1):
        company = job["company"] or "Company"
        title = job["title"] or "Software Engineer"
        location = job["location"] or "Bengaluru / India"
        url = job["url"] or "https://t.me/FroncyJobsBot"
        skills_str = ", ".join(job["skills"][:5]) if job["skills"] else "General Development"

        yoe_str = f"{job['min_yoe']}-{job['max_yoe']} YOE" if job["max_yoe"] else f"{job['min_yoe'] or 0}+ YOE"
        if not job["min_yoe"] and not job["max_yoe"]:
            yoe_str = "Fresher / Any"

        pitch_msg = (
            f"Found one that looks relevant to what you're targeting:\n\n"
            f"🏢 {company}\n"
            f"Role: {title}\n"
            f"📍 Location: {location}\n"
            f"🔗 Direct careers link: {url}\n\n"
            f"I checked the company's careers page, and the listing appears to be active.\n"
            f"Is this the kind of opportunity you'd consider applying for?"
        )

        msg_body = (
            f"<b>Option {idx}: {html.escape(company)} ({html.escape(title)})</b>\n"
            f"🟢 <b>Experience:</b> {html.escape(yoe_str)}\n"
            f"📍 <b>Location:</b> {html.escape(location)}\n"
            f"🛠 <b>Skills:</b> {html.escape(skills_str)}\n"
            f"🔗 <b>Careers Link:</b> <a href=\"{html.escape(url)}\">{html.escape(url)}</a>\n\n"
            f"📋 <b>Tap box to copy for LinkedIn DM:</b>\n"
            f"<code>{html.escape(pitch_msg)}</code>"
        )

        await update.message.reply_text(msg_body, parse_mode="HTML", disable_web_page_preview=True)


async def grantpro_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """
    /grantpro <telegram_id> <days> [silent|message]
    Grant Froncy Pro to a specific user for X days.
    """
    user_id = update.effective_user.id
    if user_id != settings.ADMIN_TELEGRAM_ID:
        return

    if not context.args or len(context.args) < 2:
        await update.message.reply_text(
            "<b>Usage:</b>\n"
            "• <code>/grantpro &lt;telegram_id&gt; &lt;days&gt;</code> (Notifies user with Pro welcome message)\n"
            "• <code>/grantpro &lt;telegram_id&gt; &lt;days&gt; silent</code> (Quietly upgrades user without sending DM)\n"
            "• <code>/grantpro &lt;telegram_id&gt; &lt;days&gt; &lt;custom message&gt;</code> (Sends your custom message)\n\n"
            "<b>Examples:</b>\n"
            "<code>/grantpro 8619554269 3</code>\n"
            "<code>/grantpro 8619554269 7 silent</code>\n"
            "<code>/grantpro 8619554269 7 Hey Rahul, here is 7 days of Pro on us!</code>",
            parse_mode="HTML"
        )
        return

    try:
        target_id = int(context.args[0])
    except ValueError:
        await update.message.reply_text("❌ Telegram ID must be a numeric ID (e.g. <code>8619554269</code>).", parse_mode="HTML")
        return

    try:
        days = int(context.args[1])
        if days <= 0 or days > 365:
            await update.message.reply_text("❌ Days must be between 1 and 365.")
            return
    except ValueError:
        await update.message.reply_text("❌ Days must be a number.")
        return

    is_silent = False
    custom_msg = None
    if len(context.args) > 2:
        arg2 = context.args[2].strip().lower()
        if arg2 in ("silent", "--silent", "-s", "quiet", "none", "noannounce", "false"):
            is_silent = True
        else:
            custom_msg = " ".join(context.args[2:])

    from db.connection import get_pool
    pool = get_pool()

    async with pool.acquire() as conn:
        user_row = await conn.fetchrow(
            "SELECT telegram_id, first_name, username, plan, is_onboarded FROM users WHERE telegram_id = $1",
            target_id
        )
        if not user_row:
            await update.message.reply_text(
                f"❌ No user found with Telegram ID <code>{target_id}</code>.\n"
                f"They must open the bot and press <b>/start</b> at least once.",
                parse_mode="HTML"
            )
            return

        res = await conn.fetchrow(
            f"""
            UPDATE users 
            SET plan = 'pro',
                plan_expires_at = NOW() + INTERVAL '{days} days',
                is_trial = FALSE,
                is_deleted = FALSE,
                updated_at = NOW()
            WHERE telegram_id = $1
            RETURNING plan_expires_at
            """,
            target_id
        )

    expires_at = res["plan_expires_at"] if res else None
    exp_str = expires_at.strftime("%d %b %Y, %H:%M UTC") if expires_at else f"+{days} days"
    user_name = html.escape(user_row.get("first_name") or "User")

    msg_status = "🤫 Silent (No message sent)"
    if not is_silent:
        bot_name = (context.bot.first_name or "Froncy") if context and context.bot else "Froncy"
        if custom_msg:
            dm_text = (
                f"{custom_msg}\n\n"
                f"✨ <i>Your {bot_name} Pro access is active until {exp_str}. Use /menu to explore your Pro perks!</i>"
            )
        else:
            dm_text = (
                f"🎉 <b>{bot_name} Pro Activated!</b>\n\n"
                f"Hey {user_name}! You've been granted <b>{days} days</b> of {bot_name} Pro access (valid until <b>{exp_str}</b>).\n\n"
                f"⚡ <b>What you get:</b>\n"
                f"• Direct alerts from 500+ company career pages we monitor as openings are detected\n"
                f"• Full job match scores and skill gap breakdowns\n"
                f"• Direct application links without delays\n\n"
                f"Use /menu or /jobs to start exploring!"
            )

        try:
            await context.bot.send_message(
                chat_id=target_id,
                text=dm_text,
                parse_mode="HTML",
                disable_web_page_preview=True
            )
            msg_status = "✅ Delivered to user via Telegram"
        except Exception as e:
            msg_status = f"⚠️ Updated DB, but DM failed: {html.escape(str(e))}"

    await update.message.reply_text(
        f"💎 <b>{bot_name} Pro Granted Successfully!</b>\n\n"
        f"👤 <b>User:</b> {user_name} (<code>{target_id}</code>)\n"
        f"⏳ <b>Duration:</b> {days} days\n"
        f"📅 <b>Expires At:</b> <code>{exp_str}</code>\n"
        f"💬 <b>Notification:</b> {msg_status}",
        parse_mode="HTML"
    )
    logger.info(f"Admin granted Pro to {target_id} for {days} days (silent={is_silent})")


async def granttrial_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """
    /granttrial <telegram_id> <days> [silent|message]
    Grant a Pro Trial to a specific user for X days.
    """
    user_id = update.effective_user.id
    if user_id != settings.ADMIN_TELEGRAM_ID:
        return

    if not context.args or len(context.args) < 2:
        await update.message.reply_text(
            "<b>Usage:</b>\n"
            "• <code>/granttrial &lt;telegram_id&gt; &lt;days&gt;</code> (Notifies user with Trial welcome message)\n"
            "• <code>/granttrial &lt;telegram_id&gt; &lt;days&gt; silent</code> (Quietly activates trial without sending DM)\n"
            "• <code>/granttrial &lt;telegram_id&gt; &lt;days&gt; &lt;custom message&gt;</code> (Sends your custom message)\n\n"
            "<b>Examples:</b>\n"
            "<code>/granttrial 8619554269 3</code>\n"
            "<code>/granttrial 8619554269 7 silent</code>",
            parse_mode="HTML"
        )
        return

    try:
        target_id = int(context.args[0])
    except ValueError:
        await update.message.reply_text("❌ Telegram ID must be a numeric ID (e.g. <code>8619554269</code>).", parse_mode="HTML")
        return

    try:
        days = int(context.args[1])
        if days <= 0 or days > 365:
            await update.message.reply_text("❌ Days must be between 1 and 365.")
            return
    except ValueError:
        await update.message.reply_text("❌ Days must be a number.")
        return

    is_silent = False
    custom_msg = None
    if len(context.args) > 2:
        arg2 = context.args[2].strip().lower()
        if arg2 in ("silent", "--silent", "-s", "quiet", "none", "noannounce", "false"):
            is_silent = True
        else:
            custom_msg = " ".join(context.args[2:])

    from db.connection import get_pool
    pool = get_pool()

    async with pool.acquire() as conn:
        user_row = await conn.fetchrow(
            "SELECT telegram_id, first_name, username, plan, is_onboarded FROM users WHERE telegram_id = $1",
            target_id
        )
        if not user_row:
            await update.message.reply_text(
                f"❌ No user found with Telegram ID <code>{target_id}</code>.\n"
                f"They must open the bot and press <b>/start</b> at least once.",
                parse_mode="HTML"
            )
            return

        res = await conn.fetchrow(
            f"""
            UPDATE users 
            SET plan = 'trial',
                is_trial = TRUE,
                trial_expires_at = NOW() + INTERVAL '{days} days',
                trial_used = TRUE,
                is_deleted = FALSE,
                updated_at = NOW()
            WHERE telegram_id = $1
            RETURNING trial_expires_at
            """,
            target_id
        )

    expires_at = res["trial_expires_at"] if res else None
    exp_str = expires_at.strftime("%d %b %Y, %H:%M UTC") if expires_at else f"+{days} days"
    user_name = html.escape(user_row.get("first_name") or "User")

    msg_status = "🤫 Silent (No message sent)"
    if not is_silent:
        bot_name = (context.bot.first_name or "Froncy") if context and context.bot else "Froncy"
        if custom_msg:
            dm_text = (
                f"{custom_msg}\n\n"
                f"✨ <i>Your {bot_name} trial access is active until {exp_str}. Use /menu to explore!</i>"
            )
        else:
            dm_text = (
                f"🎉 <b>{bot_name} Pro Trial Activated!</b>\n\n"
                f"Hey {user_name}! You've been granted a <b>{days}-day Pro Trial</b> (valid until <b>{exp_str}</b>).\n\n"
                f"⚡ You will now receive alerts from 500+ company career pages we monitor as new jobs matching your profile are detected.\n\n"
                f"Use /menu to explore your trial features!"
            )

        try:
            await context.bot.send_message(
                chat_id=target_id,
                text=dm_text,
                parse_mode="HTML",
                disable_web_page_preview=True
            )
            msg_status = "✅ Delivered to user via Telegram"
        except Exception as e:
            msg_status = f"⚠️ Updated DB, but DM failed: {html.escape(str(e))}"

    await update.message.reply_text(
        f"⏳ <b>{bot_name} Trial Granted Successfully!</b>\n\n"
        f"👤 <b>User:</b> {user_name} (<code>{target_id}</code>)\n"
        f"⏳ <b>Duration:</b> {days} days\n"
        f"📅 <b>Expires At:</b> <code>{exp_str}</code>\n"
        f"💬 <b>Notification:</b> {msg_status}",
        parse_mode="HTML"
    )
    logger.info(f"Admin granted Trial to {target_id} for {days} days (silent={is_silent})")


async def revokepro_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """
    /revokepro <telegram_id> - Downgrade a user back to the Free plan.
    """
    user_id = update.effective_user.id
    if user_id != settings.ADMIN_TELEGRAM_ID:
        return

    if not context.args or len(context.args) < 1:
        await update.message.reply_text(
            "<b>Usage:</b> <code>/revokepro &lt;telegram_id&gt;</code>\n"
            "Example: <code>/revokepro 8619554269</code>",
            parse_mode="HTML"
        )
        return

    try:
        target_id = int(context.args[0])
    except ValueError:
        await update.message.reply_text("❌ Telegram ID must be a numeric ID.", parse_mode="HTML")
        return

    from db.connection import get_pool
    pool = get_pool()

    async with pool.acquire() as conn:
        user_row = await conn.fetchrow(
            "SELECT telegram_id, first_name, username, plan FROM users WHERE telegram_id = $1",
            target_id
        )
        if not user_row:
            await update.message.reply_text(f"❌ No user found with ID <code>{target_id}</code>.", parse_mode="HTML")
            return

        await conn.execute(
            """
            UPDATE users 
            SET plan = 'free',
                is_trial = FALSE,
                plan_expires_at = NULL,
                trial_expires_at = NULL,
                updated_at = NOW()
            WHERE telegram_id = $1
            """,
            target_id
        )

    user_name = html.escape(user_row.get("first_name") or "User")
    await update.message.reply_text(
        f"✅ <b>Plan Revoked:</b> User {user_name} (<code>{target_id}</code>) has been downgraded back to <b>Free</b>.",
        parse_mode="HTML"
    )
    logger.info(f"Admin revoked plan for {target_id}")


async def probefaang_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """/probefaang - Probe Apple, Google, and Eightfold from the current server IP."""
    user_id = update.effective_user.id
    if user_id != settings.ADMIN_TELEGRAM_ID:
        return

    msg = await update.message.reply_text("🔍 Probing FAANG endpoints from server container...")

    import httpx
    results = []
    headers = {
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/122.0.0.0 Safari/537.36",
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
        "Accept-Language": "en-US,en;q=0.9",
    }

    # 0. Outbound IP
    server_ip = "Unknown"
    try:
        async with httpx.AsyncClient(timeout=5.0) as client:
            ip_resp = await client.get("https://api.ipify.org?format=json")
            server_ip = ip_resp.json().get("ip", "Unknown")
    except Exception:
        pass
    results.append(f"🌐 <b>Server Container IP:</b> <code>{server_ip}</code>")

    # 1. Apple
    try:
        async with httpx.AsyncClient(timeout=15.0, follow_redirects=True) as client:
            resp = await client.get("https://jobs.apple.com/en-in/search?sort=relevance", headers=headers)
            has_data = "__staticRouterHydrationData" in resp.text
            status_emoji = "✅" if resp.status_code == 200 and has_data else "❌"
            results.append(
                f"{status_emoji} <b>Apple Jobs:</b> HTTP {resp.status_code} ({len(resp.text)} bytes)\n"
                f"   • Hydration data: {'Found' if has_data else 'MISSING'}"
            )
    except Exception as e:
        results.append(f"❌ <b>Apple Jobs:</b> Error: {e}")

    # 2. Google
    try:
        async with httpx.AsyncClient(timeout=15.0, follow_redirects=True) as client:
            resp = await client.get("https://careers.google.com/jobs/results/", headers=headers)
            has_data = "AF_initDataCallback" in resp.text
            status_emoji = "✅" if resp.status_code == 200 and has_data else "❌"
            results.append(
                f"{status_emoji} <b>Google Careers:</b> HTTP {resp.status_code} ({len(resp.text)} bytes)\n"
                f"   • AF_initDataCallback: {'Found' if has_data else 'MISSING'}"
            )
    except Exception as e:
        results.append(f"❌ <b>Google Careers:</b> Error: {e}")

    # 3. Eightfold (Netflix)
    try:
        async with httpx.AsyncClient(timeout=15.0, follow_redirects=True) as client:
            resp = await client.get("https://explore.jobs.netflix.net/api/pcsx/search?domain=netflix.com", headers=headers)
            status_emoji = "✅" if resp.status_code == 200 else ("⚠️ 403 (CF Blocked)" if resp.status_code == 403 else "❌")
            results.append(f"{status_emoji} <b>Eightfold (Netflix):</b> HTTP {resp.status_code} ({len(resp.text)} bytes)")
    except Exception as e:
        results.append(f"❌ <b>Eightfold:</b> Error: {e}")

    await msg.edit_text("\n\n".join(results), parse_mode="HTML")


