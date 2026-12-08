"""
Upgrade and Payment handlers — dynamic pricing with early adopter scarcity.
"""
from telegram import Update, InlineKeyboardMarkup, InlineKeyboardButton
from telegram.ext import ContextTypes
from loguru import logger

from db.users import get_user
from db.connection import get_pool
from services.payment_service import create_subscription_link
from services.pricing_service import get_current_pricing
from utils import keyboards, messages
from utils.helpers import escape_md


async def upgrade_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Handle /upgrade — show dynamic pricing based on early adopter status."""
    user_id = update.effective_user.id
    bot_id = context.bot_data.get('bot_id', 1)
    user = await get_user(user_id, bot_id=bot_id)

    if not user:
        if update.callback_query:
            await update.callback_query.answer()
            await update.callback_query.edit_message_text("Please /start first.")
        else:
            await update.message.reply_text("Please /start first.")
        return

    plan = user.get("plan", "free")
    if plan == "pro":
        msg = escape_md("✅ You're already on Pro!")
        if update.callback_query:
            await update.callback_query.answer()
            await update.callback_query.edit_message_text(msg, parse_mode="MarkdownV2")
        else:
            await update.message.reply_text(msg, parse_mode="MarkdownV2")
        return

    # Get dynamic pricing + 7-day healthy company count (fail-safe)
    from config import settings
    from db.career_sources import get_tracked_companies_summary
    db_pool = get_pool()
    pricing = None
    try:
        pricing = await get_current_pricing(db_pool)
    except Exception as e:
        logger.warning(f"Could not fetch pricing in upgrade_command: {e}")

    tracked_count = None
    try:
        summary = await get_tracked_companies_summary()
        tracked_count = summary.get("count") or None
    except Exception:
        pass

    use_v2 = getattr(settings, "UPGRADE_COPY_V2", True)
    logger.info(f"[Funnel] event=upgrade_page_viewed user={user_id} bot={bot_id} copy_v2={use_v2}")

    price_val = (pricing or {}).get("current_price")
    if (pricing or {}).get("is_early_adopter_active"):
        msg = messages.upgrade_early_adopter_message(pricing, bot_name=context.bot.first_name, tracked_count=tracked_count)
        if use_v2:
            btn_label = f"⚡ Unlock Instant Alerts (₹{int(price_val)}/mo)" if price_val else "⚡ Unlock Instant Alerts (Pro)"
        else:
            btn_label = f"💳 Lock in ₹{int(price_val)}/mo Now" if price_val else "💳 Upgrade to Pro"
    else:
        msg = messages.upgrade_regular_message(pricing, bot_name=context.bot.first_name, tracked_count=tracked_count)
        if use_v2:
            btn_label = f"⚡ Unlock Instant Alerts (₹{int(price_val)}/mo)" if price_val else "⚡ Unlock Instant Alerts (Pro)"
        else:
            btn_label = f"💳 Upgrade to Pro (₹{int(price_val)}/mo)" if price_val else "💳 Upgrade to Pro"

    kb = InlineKeyboardMarkup([
        [InlineKeyboardButton(btn_label, callback_data="upgrade_pro")],
        [InlineKeyboardButton("🔙 Back to Menu", callback_data="back_menu")]
    ])

    if update.callback_query:
        await update.callback_query.answer()
        await update.callback_query.edit_message_text(msg, reply_markup=kb, parse_mode="MarkdownV2")
    else:
        await update.message.reply_text(msg, reply_markup=kb, parse_mode="MarkdownV2")


async def checkout_handler(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Generate and send Razorpay payment link with current dynamic price."""
    query = update.callback_query
    await query.answer()

    user_id = update.effective_user.id
    bot_id = context.bot_data.get('bot_id', 1)
    # Detect upgrade clicks originating from the onboarding preview card
    try:
        src_msg = query.message
        has_onb_btn = any(
            getattr(btn, "callback_data", "").endswith("_onb")
            for row in (getattr(getattr(src_msg, "reply_markup", None), "inline_keyboard", None) or [])
            for btn in row
        )
        msg_text = getattr(src_msg, "text", None) or ""
        if has_onb_btn or ("Profile setup complete" in msg_text) or ("Free Plan Active" in msg_text):
            logger.info(f"[OnbPreviewClick] user={user_id} bot={bot_id} action=upgrade source=onb_preview")
    except Exception:
        pass
    from config import settings
    use_v2 = getattr(settings, "UPGRADE_COPY_V2", True)
    src_label = "onb_preview" if ("Profile setup complete" in (getattr(query.message, "text", None) or "") or "Free Plan Active" in (getattr(query.message, "text", None) or "")) else "upgrade_cta"
    logger.info(f"[Funnel] event=upgrade_tap user={user_id} bot={bot_id} src={src_label} copy_v2={use_v2}")

    db_pool = get_pool()
    back_kb = InlineKeyboardMarkup([
        [InlineKeyboardButton("🔙 Back to Plans", callback_data="menu_upgrade")]
    ])

    try:
        pricing = await get_current_pricing(db_pool)
    except Exception as e:
        logger.warning(f"Pricing fetch failed during checkout for user={user_id}: {e}")
        pricing = None

    raw_amount = (pricing or {}).get("current_price")
    try:
        amount = int(raw_amount) if raw_amount is not None else 0
    except (TypeError, ValueError):
        amount = 0

    if amount <= 0:
        logger.warning(f"[Funnel] event=checkout_blocked reason=pricing_unavailable user={user_id} bot={bot_id}")
        await query.edit_message_text(
            "⚠️ *Pricing is temporarily unavailable\\.*\n\n"
            "We couldn't load the live plan price right now, so checkout was paused safely\\. Please try again shortly\\.",
            reply_markup=back_kb,
            parse_mode="MarkdownV2",
        )
        return

    try:
        await query.edit_message_text("⏳ Generating secure payment link...")

        is_early = bool((pricing or {}).get("is_early_adopter_active", False))
        # Get the Guru bot_id so the subscription is attributed to the correct tenant
        bot_id = context.bot_data.get("bot_id", 1)

        url = await create_subscription_link(
            plan="pro",
            telegram_id=user_id,
            db_pool=db_pool,
            amount=amount,
            is_early_adopter=is_early,
            bot_id=bot_id,
        )

        if url:
            logger.info(f"[Funnel] event=checkout_opened user={user_id} bot={bot_id} amount={amount} copy_v2={use_v2}")
            price_label = f"₹{amount}"
            daily_val = round(float(amount) / 30.0, 1)
            kb = InlineKeyboardMarkup([
                [InlineKeyboardButton(f"💳 Pay {price_label}/mo (Tap Here)", url=url)],
                [InlineKeyboardButton("🔙 Back to Plans", callback_data="menu_upgrade")]
            ])
            if use_v2:
                plan_line = escape_md(f"Plan: Pro — ₹{amount}/month (renews monthly · ~₹{daily_val}/day)")
                checkout_text = (
                    "✅ *Your checkout link is ready\\!*\n\n"
                    f"*{plan_line}*\n"
                    "Tap below to complete payment securely via Razorpay\\.\n\n"
                    "Your Pro access activates once payment is confirmed\\.\n"
                    "_Cancel anytime in Settings\\._"
                )
            else:
                checkout_text = (
                    f"✅ *Your payment link is ready\\!*\n\n"
                    f"Tap the button below to upgrade to *Pro* securely via Razorpay\\.\n\n"
                    "Your account upgrades automatically within 1 minute of payment\\."
                )
            await query.edit_message_text(
                checkout_text,
                reply_markup=kb,
                parse_mode="MarkdownV2"
            )
        else:
            await query.edit_message_text(
                "❌ Could not generate a payment link\\. Please try again\\.",
                reply_markup=back_kb,
                parse_mode="MarkdownV2"
            )

    except Exception as e:
        logger.error(f"checkout_handler crashed for user={user_id}: {e}")
        try:
            await query.edit_message_text(
                "❌ Something went wrong\\. Please try again\\.",
                reply_markup=back_kb,
                parse_mode="MarkdownV2"
            )
        except Exception:
            pass
