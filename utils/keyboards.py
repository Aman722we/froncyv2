"""
Reusable InlineKeyboardMarkup builders for all bot flows.
Matches the UX Design document exactly.
"""
from telegram import InlineKeyboardButton, InlineKeyboardMarkup
from urllib.parse import urlparse
from config import settings


# ──────────────────────────────────────────────
# Onboarding
# ──────────────────────────────────────────────

def onboarding_welcome_keyboard() -> InlineKeyboardMarkup:
    """Step 1: What describes you?"""
    return InlineKeyboardMarkup([
        [
            InlineKeyboardButton("🔍 Actively Job Hunting", callback_data="onboard_hunting"),
            InlineKeyboardButton("📚 Just Exploring", callback_data="onboard_exploring"),
        ]
    ])


SKILL_CATEGORIES = {
    "🛠️ Core Front-End": ["HTML", "CSS", "JavaScript", "TypeScript"],
    # FUTURE (multi-role): "⚙️ Core Backend": ["Node.js", "Express", "MongoDB", "PostgreSQL", "MySQL"],
    "⚡ Frameworks": ["React", "Next.js", "Vue", "Angular", "Svelte", "React Native"],
    "🎨 Styling & UI": ["Tailwind", "Bootstrap", "Figma", "Framer"],
    # FUTURE (multi-role): "⚙️ Tools & DevOps": ["Git", "GitHub", "GraphQL", "CI/CD", "Docker"]
}

# Flatten for easy validation
ALL_SKILLS = [skill for category in SKILL_CATEGORIES.values() for skill in category]


def skills_keyboard(selected: list[str] | None = None) -> InlineKeyboardMarkup:
    """Step 2: Skill selection grid with categorized checkmarks."""
    selected = selected or []
    buttons = []

    for category_name, skills in SKILL_CATEGORIES.items():
        # Add visual separator / header (non-clickable)
        buttons.append([InlineKeyboardButton(f"── {category_name} ──", callback_data="ignore")])
        
        row = []
        for skill in skills:
            check = "✅ " if skill.lower() in [s.lower() for s in selected] else ""
            row.append(
                InlineKeyboardButton(
                    f"{check}{skill}",
                    callback_data=f"skill_{skill.lower().replace('.', '').replace(' ', '_').replace('/', '_')}",
                )
            )
            if len(row) == 2:
                buttons.append(row)
                row = []
        if row:
            buttons.append(row)

    buttons.append([InlineKeyboardButton("➕ Add your own skills", callback_data="add_custom_skill")])
    
    if selected:
        buttons.append([InlineKeyboardButton("Next ▶️", callback_data="skills_done")])

    return InlineKeyboardMarkup(buttons)


def experience_keyboard(prefix: str = "exp_") -> InlineKeyboardMarkup:
    """Step 2.5: Years of Experience — limited to fresher range (0-1 yr)."""
    return InlineKeyboardMarkup([
        [
            InlineKeyboardButton("🎓 Fresher (0 yrs)", callback_data=f"{prefix}0"),
            InlineKeyboardButton("🌱 1 Year", callback_data=f"{prefix}1"),
        ],
        # FUTURE (mid-senior): [
        #     InlineKeyboardButton("🚀 2 Years", callback_data=f"{prefix}2"),
        #     InlineKeyboardButton("🔥 2+ Years", callback_data=f"{prefix}2_plus"),
        # ]
    ])


def location_keyboard() -> InlineKeyboardMarkup:
    """Step 3: Location preference."""
    return InlineKeyboardMarkup([
        [
            InlineKeyboardButton("🏠 Remote Only", callback_data="loc_remote"),
            InlineKeyboardButton("🏢 Onsite Only", callback_data="loc_onsite"),
        ],
        [
            InlineKeyboardButton("🌍 Hybrid Only", callback_data="loc_hybrid"),
            InlineKeyboardButton("🔄 All", callback_data="loc_all"),
        ]
    ])


def role_keyboard(prefix: str = "role_") -> InlineKeyboardMarkup:
    """Role preference selection — full tech role picker."""
    return InlineKeyboardMarkup([
        [
            InlineKeyboardButton("🎨 Frontend", callback_data=f"{prefix}frontend"),
            InlineKeyboardButton("⚙️ Backend", callback_data=f"{prefix}backend"),
        ],
        [
            InlineKeyboardButton("🌐 Full Stack", callback_data=f"{prefix}fullstack"),
            InlineKeyboardButton("🚀 DevOps", callback_data=f"{prefix}devops"),
        ],
        [
            InlineKeyboardButton("📱 Mobile", callback_data=f"{prefix}mobile"),
            InlineKeyboardButton("📊 Data / ML", callback_data=f"{prefix}data"),
        ],
        [
            InlineKeyboardButton("✍️ Type my own role", callback_data=f"{prefix}custom"),
        ],
    ])


def resume_prompt_keyboard() -> InlineKeyboardMarkup:
    """Step 4: Resume upload prompt."""
    return InlineKeyboardMarkup([
        [
            InlineKeyboardButton("🎯 My Profile", callback_data="menu_profile"),
            InlineKeyboardButton("⏭ Skip for now", callback_data="resume_skip"),
        ]
    ])


def onboarding_complete_keyboard(
    tracked_url: str | None = None,
    tracked_count: int | None = None,
    bot_name: str = "Froncy",
) -> InlineKeyboardMarkup:
    """Post-onboarding actions."""
    rows = [
        [
            InlineKeyboardButton("🔍 View Jobs Now", callback_data="menu_jobs"),
            InlineKeyboardButton("🔙 Main Menu", callback_data="back_menu"),
        ],
    ]
    if tracked_url:
        from utils.helpers import format_tracked_companies_count
        display_count = format_tracked_companies_count(tracked_count)
        label = (
            f"📋 Tracked Companies by {bot_name} ({display_count})"
            if display_count != "curated"
            else f"📋 Tracked Companies by {bot_name}"
        )
        rows.append([InlineKeyboardButton(label, url=tracked_url)])
    return InlineKeyboardMarkup(rows)


def onboarding_preview_keyboard(
    jobs: list[dict],
    **kwargs,
) -> InlineKeyboardMarkup | None:
    """View #1..#3 buttons attached to post-onboarding preview message 1."""
    if not jobs:
        return None
    return InlineKeyboardMarkup([[
        InlineKeyboardButton(f"View #{idx}", callback_data=f"manual_view_{job['id']}_onb")
        for idx, job in enumerate(jobs[:3], 1)
    ]])


def onboarding_plan_actions_keyboard(
    plan: str = "free",
    upgrade_price: int | None = None,
    tracked_url: str | None = None,
    tracked_count: int | None = None,
    bot_name: str = "Froncy",
) -> InlineKeyboardMarkup:
    """Action keyboard attached to post-onboarding plan status message 2."""
    rows = []
    if plan == "free":
        from config import settings
        if getattr(settings, "UPGRADE_COPY_V2", True):
            cta_label = (
                f"⚡ Unlock Instant Alerts (₹{upgrade_price}/mo)"
                if upgrade_price
                else "⚡ Unlock Instant Alerts (Pro)"
            )
        else:
            price_suffix = f" (₹{upgrade_price}/mo)" if upgrade_price else ""
            cta_label = f"💎 Upgrade to Pro{price_suffix}"
        rows.append([InlineKeyboardButton(cta_label, callback_data="upgrade_pro")])

    rows.append([
        InlineKeyboardButton("💼 Browse Daily Feed", callback_data="menu_daily"),
        InlineKeyboardButton("🔙 Main Menu", callback_data="back_menu"),
    ])

    if tracked_url:
        from utils.helpers import format_tracked_companies_count
        display_count = format_tracked_companies_count(tracked_count)
        label = (
            f"📋 Tracked Companies by {bot_name} ({display_count})"
            if display_count != "curated"
            else f"📋 Tracked Companies by {bot_name}"
        )
        rows.append([InlineKeyboardButton(label, url=tracked_url)])

    return InlineKeyboardMarkup(rows)


# ──────────────────────────────────────────────
# Main Menu
# ──────────────────────────────────────────────

def main_menu_keyboard(plan: str = "free", upgrade_price: int | None = None) -> InlineKeyboardMarkup:
    """Main menu dynamic rendering based on plan. upgrade_price shown on button when free plan."""
    buttons = [
        [
            InlineKeyboardButton("🔍 Browse Jobs", callback_data="menu_jobs"),
            InlineKeyboardButton("📅 Daily Feed", callback_data="menu_daily"),
        ],
        [
            InlineKeyboardButton("💾 Saved Jobs", callback_data="menu_saved"),
            InlineKeyboardButton("📋 My Applications", callback_data="tracker"),
        ],
    ]
    buttons.append([
        InlineKeyboardButton("🏢 Target Companies", callback_data="settings_companies"),
        InlineKeyboardButton("🎯 My Profile", callback_data="menu_profile"),
    ])
    if plan != "pro":
        buttons.append([
            InlineKeyboardButton("🎁 Refer a Friend (Earn 5 Free Pro Days!)", callback_data="menu_refer"),
        ])
        price_label = f"₹{upgrade_price}/mo" if upgrade_price else "Upgrade"
        buttons.append([
            InlineKeyboardButton(f"💎 Go Pro ({price_label})", callback_data="menu_upgrade"),
        ])

    return InlineKeyboardMarkup(buttons)



# ──────────────────────────────────────────────
# Jobs
# ──────────────────────────────────────────────

def job_list_keyboard(jobs: list[dict], plan: str, total_count: int = 0, page: int = 1, total_active: int = 0) -> InlineKeyboardMarkup:
    """Apply buttons for each job in the listing, with pagination and filters."""
    buttons = []

    # Apply buttons row
    apply_row = []
    
    # Render jobs 1 through 5 relative to their spot on the page
    for i, job in enumerate(jobs[:5], 1):
        num = ["1️⃣", "2️⃣", "3️⃣", "4️⃣", "5️⃣"][i - 1]
        
        is_manual = job.get("is_manual", False)
        prefix = "manual" if is_manual else "job"
        
        apply_row.append(
            InlineKeyboardButton(f"{num} Apply", callback_data=f"{prefix}_view_{job['id']}")
        )
            
        if len(apply_row) == 3:
            buttons.append(apply_row)
            apply_row = []

    if apply_row:
        buttons.append(apply_row)

    # Pagination controls
    nav_row = []
    if page > 1:
        nav_row.append(InlineKeyboardButton("◀️ Previous", callback_data=f"jobs_page_{page - 1}"))
        
    if plan == "free":
        # Free users: browse up to 2 pages (10 jobs max)
        if page < 2 and total_count > 5:
            nav_row.append(InlineKeyboardButton("Next ▶️", callback_data=f"jobs_page_{page + 1}"))
    else:
        # Pro / Trial: browse all available pages
        if (page * 5) < total_count:
            nav_row.append(InlineKeyboardButton("Next ▶️", callback_data=f"jobs_page_{page + 1}"))

    if nav_row:
        buttons.append(nav_row)

    # For free users on the last viewable page (page 2), show prompt to unlock all jobs
    if plan == "free" and page >= 2:
        count_label = f"{total_active}+ " if total_active else ""
        buttons.append([
            InlineKeyboardButton(
                f"🔒 Browse all {count_label}jobs (Upgrade to Pro)",
                callback_data="menu_upgrade",
            )
        ])

    filter_btn = InlineKeyboardButton("⚙️ Filters", callback_data="jobs_filter_menu")
    if plan == "free":
        filter_btn = InlineKeyboardButton("🔒 Filters (Pro)", callback_data="menu_upgrade")

    buttons.append([
        InlineKeyboardButton("🔙 Back to Menu", callback_data="back_menu"),
        filter_btn,
    ])

    return InlineKeyboardMarkup(buttons)



def daily_feed_keyboard(jobs: list[dict], plan: str) -> InlineKeyboardMarkup:
    """12-job grid for the daily curated feed."""
    buttons = []
    apply_row = []
    
    for i, job in enumerate(jobs[:12], 1):
        is_manual = job.get("is_manual", False)
        prefix = "manual" if is_manual else "job"
        
        apply_row.append(
            InlineKeyboardButton(f"[{i}] Apply", callback_data=f"{prefix}_view_{job['id']}_daily")
        )
            
        if len(apply_row) == 3:
            buttons.append(apply_row)
            apply_row = []

    if apply_row:
        buttons.append(apply_row)

    if plan == "free":
        buttons.append([
            InlineKeyboardButton("💎 Unlock Instant Drops (Pro)", callback_data="upgrade_pro")
        ])

    buttons.append([
        InlineKeyboardButton("🔙 Back to Menu", callback_data="back_menu"),
        InlineKeyboardButton("⚙️ Manage Alerts", callback_data="settings_notifications"),
    ])

    return InlineKeyboardMarkup(buttons)


def filter_menu_keyboard(filters: dict) -> InlineKeyboardMarkup:
    """Keyboard for selecting job filters."""
    f_exp = filters.get("exp", "any")
    f_time = filters.get("time", "any")
    f_match = filters.get("match", "any")
    f_loc = filters.get("loc", "any")
    f_stream = filters.get("stream", "mine")

    return InlineKeyboardMarkup([
        [InlineKeyboardButton("🎯 Stream", callback_data="ignore")],
        [
            InlineKeyboardButton("✅ My Stream" if f_stream == "mine" else "My Stream", callback_data="filter_stream_mine"),
            InlineKeyboardButton("✅ All Streams" if f_stream == "all" else "All Streams", callback_data="filter_stream_all"),
        ],
        [InlineKeyboardButton("🧠 Experience", callback_data="ignore")],
        [
            InlineKeyboardButton("✅ 0 YOE" if f_exp == "0" else "0 YOE", callback_data="filter_exp_0"),
            InlineKeyboardButton("✅ 1 YOE" if f_exp == "1" else "1 YOE", callback_data="filter_exp_1"),
            InlineKeyboardButton("✅ 2 YOE" if f_exp == "2" else "2 YOE", callback_data="filter_exp_2"),
        ],
        [
            InlineKeyboardButton("✅ 3+ YOE" if f_exp == "3" else "3+ YOE", callback_data="filter_exp_3"),
            InlineKeyboardButton("✅ Any" if f_exp == "any" else "Any", callback_data="filter_exp_any"),
        ],
        [InlineKeyboardButton("── Location ──", callback_data="ignore")],
        [
            InlineKeyboardButton("✅ Remote" if f_loc == "remote" else "Remote", callback_data="filter_loc_remote"),
            InlineKeyboardButton("✅ Onsite" if f_loc == "onsite" else "Onsite", callback_data="filter_loc_onsite"),
            InlineKeyboardButton("✅ Any" if f_loc == "any" else "Any", callback_data="filter_loc_any"),
        ],
        [InlineKeyboardButton("── Recency ──", callback_data="ignore")],
        [
            InlineKeyboardButton("✅ <24h" if f_time == "1d" else "<24h", callback_data="filter_time_1d"),
            InlineKeyboardButton("✅ <3 Days" if f_time == "3d" else "<3 Days", callback_data="filter_time_3d"),
            InlineKeyboardButton("✅ Any" if f_time == "any" else "Any", callback_data="filter_time_any"),
        ],
        [InlineKeyboardButton("── Match Level ──", callback_data="ignore")],
        [
            InlineKeyboardButton("✅ High (>70%)" if f_match == "high" else "High (>70%)", callback_data="filter_match_high"),
            InlineKeyboardButton("✅ Medium (>40%)" if f_match == "med" else "Medium (>40%)", callback_data="filter_match_med"),
            InlineKeyboardButton("✅ Any" if f_match == "any" else "Any", callback_data="filter_match_any"),
        ],
        [
            InlineKeyboardButton("🗑 Clear", callback_data="filter_clear"),
            InlineKeyboardButton("▶️ Apply Filters", callback_data="menu_jobs_filtered")
        ]
    ])


def job_detail_keyboard(job: dict, plan: str, score: int = -1, from_saved: bool = False, from_daily: bool = False, from_onb: bool = False, user_id: int | None = None, apply_smart_locked: bool = False, is_applied: bool = False, hr_granted: bool = False) -> InlineKeyboardMarkup:
    """Actions for a single job detail view.
    Layout:
        Row 1: [Cover Letter]
        Row 2: [Mark as Applied]  [Remind Me]
        Row 3: [Open Link]  [Back]
        (Apply Smart and ATS Resume temporarily hidden for MVP)"""
    is_manual = job.get("is_manual", False)
    prefix = "manual" if is_manual else "job"
    cl_prefix = "manual_cl" if is_manual else "cl"
    ats_prefix = "manual_ats" if is_manual else "ats"
    remind_callback = f"remind_manual_{job['id']}" if is_manual else f"remind_job_{job['id']}"
    applied_cb = f"manual_applied_{job['id']}" if is_manual else f"applied_{job['id']}"

    # Build the apply URL
    raw_url = job.get("url", "https://t.me/FroncyJobsBot")
    from utils.helpers import get_base_url
    base = get_base_url()

    if from_daily:
        src = "daily_feed"
    elif from_saved:
        src = "saved_jobs"
    elif from_onb:
        src = "onb_preview"
    else:
        src = "browse_jobs"

    if base and user_id:
        apply_url = f"{base}/r/{job['id']}?uid={user_id}&src={src}"
    else:
        apply_url = raw_url

    buttons = []

    # Row 1: Cover Letter (gated by ENABLE_COVER_LETTER)
    if getattr(settings, "ENABLE_COVER_LETTER", False):
        buttons.append([
            InlineKeyboardButton("✍️ Cover Letter", callback_data=f"{cl_prefix}_generate_{job['id']}"),
        ])
    
    # Row 3: Mark as Applied (or "✅ Applied" if already applied) + Remind Me
    applied_label = "✅ Applied" if is_applied else "✅ Mark as Applied"
    buttons.append([
        InlineKeyboardButton(applied_label, callback_data=applied_cb),
        InlineKeyboardButton("⏳ Remind Me", callback_data=remind_callback),
    ])

    # Row 4: Open Link + Back (split)
    if from_saved:
        back_cb = "menu_saved"
        back_label = "⬅️ Back to Saved"
    elif from_daily:
        back_cb = "menu_daily"
        back_label = "⬅️ Back to Feed"
    elif from_onb:
        back_cb = "menu_daily"
        back_label = "⬅️ Back to Daily Feed"
    else:
        back_cb = "menu_jobs"
        back_label = "⬅️ Back to Jobs"

    cid = job.get("company_id")
    if cid:
        cname = (job.get("company") or "Company")[:15]
        buttons.append([
            InlineKeyboardButton(f"➕ Follow {cname}", callback_data=f"cf_fw:{cid}"),
            InlineKeyboardButton("🔕 Mute", callback_data=f"cf_mt:{cid}"),
        ])

    buttons.append([
        InlineKeyboardButton("🔗 Open Link", url=apply_url),
        InlineKeyboardButton(back_label, callback_data=back_cb),
    ])

    return InlineKeyboardMarkup(buttons)


# ──────────────────────────────────────────────
# Cover Letter
# ──────────────────────────────────────────────

def cover_letter_result_keyboard(job_id: int, is_manual: bool = False) -> InlineKeyboardMarkup:
    """Actions after cover letter is generated."""
    cl_prefix = "manual_cl" if is_manual else "cl"
    back_prefix = "manual_view" if is_manual else "job_view"
    return InlineKeyboardMarkup([
        [
            InlineKeyboardButton("📋 Copy Text", callback_data=f"{cl_prefix}_copy_{job_id}"),
            InlineKeyboardButton("🔄 Regenerate", callback_data=f"{cl_prefix}_regen_{job_id}"),
        ],
        [
            InlineKeyboardButton("✏️ Formal", callback_data=f"{cl_prefix}_tone_formal_{job_id}"),
            InlineKeyboardButton("✏️ Friendly", callback_data=f"{cl_prefix}_tone_friendly_{job_id}"),
            InlineKeyboardButton("✏️ Concise", callback_data=f"{cl_prefix}_tone_concise_{job_id}"),
        ],
        [
            InlineKeyboardButton("🔙 Back to Job", callback_data=f"{back_prefix}_{job_id}"),
        ],
    ])


def cover_letter_limit_keyboard() -> InlineKeyboardMarkup:
    """Shown when free user hits daily cover letter limit."""
    return InlineKeyboardMarkup([
        [
            InlineKeyboardButton("💎 Upgrade to Pro", callback_data="upgrade_pro"),
        ],
        [
            InlineKeyboardButton("🔙 Back", callback_data="back_menu"),
        ],
    ])


# ──────────────────────────────────────────────
# Auto-Apply
# ──────────────────────────────────────────────




# ──────────────────────────────────────────────
# Resume
# ──────────────────────────────────────────────

def resume_keyboard(has_resume: bool, plan: str = "free") -> InlineKeyboardMarkup:
    """Resume/Profile actions (RFC-009)."""
    return InlineKeyboardMarkup([
        [
            InlineKeyboardButton("🔄 Refresh via Resume (PDF)", callback_data="profile_refresh_resume"),
            InlineKeyboardButton("✏️ Edit Skills", callback_data="settings_skills"),
        ],
        [
            InlineKeyboardButton("🎯 My Profile", callback_data="menu_profile"),
            InlineKeyboardButton("🔙 Back to Menu", callback_data="back_menu")
        ]
    ])


# ──────────────────────────────────────────────
# Upgrade / Plans
# ──────────────────────────────────────────────

def upgrade_keyboard() -> InlineKeyboardMarkup:
    """Fallback subscription plan selection (used if dynamic handler fails)."""
    return InlineKeyboardMarkup([
        [
            InlineKeyboardButton("💳 Pay via UPI/Card", callback_data="upgrade_pro"),
        ],
        [
            InlineKeyboardButton("🔙 Back to Menu", callback_data="back_menu"),
        ],
    ])


# ──────────────────────────────────────────────
# Settings
# ──────────────────────────────────────────────

def settings_keyboard(is_active_pro: bool | dict = False, *args, **kwargs) -> InlineKeyboardMarkup:
    """Settings menu organized logically into profile, preferences, and account controls."""
    if isinstance(is_active_pro, dict):
        user = is_active_pro
        is_pro = (user.get("plan") not in ("free", None) and user.get("subscription_status") == "active")
    else:
        is_pro = bool(is_active_pro)

    buttons = [
        # Profile Matching (Stream & Skills)
        [
            InlineKeyboardButton("🏷 Edit Skills", callback_data="settings_skills"),
            InlineKeyboardButton("🎯 Change Stream", callback_data="settings_role"),
        ],
        # Experience & Batch
        [
            InlineKeyboardButton("🧠 Experience", callback_data="settings_experience"),
            InlineKeyboardButton("🎓 Batch Year", callback_data="settings_batch"),
        ],
        # Location & Companies (Discovery Filters)
        [
            InlineKeyboardButton("💼 Work Mode", callback_data="settings_location"),
            InlineKeyboardButton("🏢 Target Companies", callback_data="settings_companies"),
        ],
        # Alerts & Status
        [
            InlineKeyboardButton("🔔 Notifications", callback_data="settings_notifications"),
            InlineKeyboardButton("📊 My Status", callback_data="settings_status"),
        ],
    ]

    # Account Controls / Danger Zone
    if is_pro:
        buttons.append([
            InlineKeyboardButton("🛑 Cancel Pro", callback_data="settings_cancel_sub"),
            InlineKeyboardButton("🗑 Delete Account", callback_data="settings_delete"),
        ])
    else:
        buttons.append([
            InlineKeyboardButton("🗑 Delete Account", callback_data="settings_delete"),
        ])

    # Navigation
    buttons.append([
        InlineKeyboardButton("🔙 Back to Menu", callback_data="back_menu"),
    ])

    return InlineKeyboardMarkup(buttons)


def confirm_delete_keyboard() -> InlineKeyboardMarkup:
    """Account deletion confirmation."""
    return InlineKeyboardMarkup([
        [
            InlineKeyboardButton("⚠️ Yes, Delete Everything", callback_data="confirm_delete_yes"),
            InlineKeyboardButton("❌ Cancel", callback_data="menu_profile"),
        ]
    ])


def saved_jobs_keyboard(jobs: list[dict]) -> InlineKeyboardMarkup:
    """Saved jobs list with remove options."""
    buttons = []
    for i, job in enumerate(jobs[:10], 1):
        is_manual = job.get("is_manual", False)
        prefix = "manual" if is_manual else "job"
        unsave_callback = f"manual_job_unsave_{job['id']}" if is_manual else f"job_unsave_{job['id']}"
        
        buttons.append([
            InlineKeyboardButton(
                f"{i}. {job['title'][:30]} ({job.get('company', 'N/A')})",
                callback_data=f"{prefix}_view_{job['id']}_saved",
            ),
            InlineKeyboardButton("🗑", callback_data=unsave_callback),
        ])

    buttons.append([
        InlineKeyboardButton("🔙 Back to Menu", callback_data="back_menu")
    ])

    return InlineKeyboardMarkup(buttons)


def notification_settings_keyboard(user: dict, is_pro: bool = False) -> InlineKeyboardMarkup:
    """Builds interactive inline keyboard for Notification Preferences (RFC-002)."""
    from datetime import datetime, timezone
    now = datetime.now(timezone.utc)
    paused_until = user.get("alerts_paused_until")
    is_paused = False
    if paused_until:
        if hasattr(paused_until, "tzinfo") and paused_until.tzinfo is None:
            paused_until = paused_until.replace(tzinfo=timezone.utc)
        is_paused = paused_until > now

    instant_on = user.get("notify_instant_alerts", True)
    daily_on = user.get("notify_daily_digest", True)
    silent_on = user.get("silent_night_mode", True)
    evening_on = user.get("notify_evening_digest", False)
    weekly_on = user.get("notify_weekly_scorecard", False)

    buttons = []

    # Row 1: Instant Alerts (Pro only)
    if is_pro:
        inst_btn = InlineKeyboardButton(
            f"🚨 Instant Drops: {'✅ ON' if instant_on else '❌ OFF'}",
            callback_data=f"notif_set_instant_{0 if instant_on else 1}"
        )
        buttons.append([inst_btn])

    # Row 2: Daily Digest & Silent Night
    buttons.append([
        InlineKeyboardButton(
            f"📬 Daily Feed: {'✅ ON' if daily_on else '❌ OFF'}",
            callback_data=f"notif_set_daily_{0 if daily_on else 1}"
        ),
        InlineKeyboardButton(
            f"🌙 Silent Night: {'✅ ON' if silent_on else '❌ OFF'}",
            callback_data=f"notif_set_silent_{0 if silent_on else 1}"
        ),
    ])

    # Row 3: Evening Saved Jobs & Friday Review
    buttons.append([
        InlineKeyboardButton(
            f"🌆 Evening Nudge: {'✅ ON' if evening_on else '❌ OFF'}",
            callback_data=f"notif_set_evening_{0 if evening_on else 1}"
        ),
        InlineKeyboardButton(
            f"📊 Friday Review: {'✅ ON' if weekly_on else '❌ OFF'}",
            callback_data=f"notif_set_weekly_{0 if weekly_on else 1}"
        ),
    ])

    # Row 4: Feed Time & Pause/Resume
    alert_time = user.get("alert_time", "09:00")
    pause_btn = (
        InlineKeyboardButton("▶️ Resume Alerts", callback_data="notif_pause_resume")
        if is_paused
        else InlineKeyboardButton("🔕 Pause Alerts", callback_data="notif_pause_menu")
    )
    buttons.append([
        InlineKeyboardButton(f"⏰ Feed Time ({alert_time})", callback_data="settings_alert_time"),
        pause_btn,
    ])

    # Back to Profile
    buttons.append([InlineKeyboardButton("🔙 Back to Profile", callback_data="menu_profile")])
    return InlineKeyboardMarkup(buttons)


def pause_duration_keyboard() -> InlineKeyboardMarkup:
    """Duration choices for pausing notifications."""
    return InlineKeyboardMarkup([
        [
            InlineKeyboardButton("⏸️ 3 Days", callback_data="notif_pause_set_3d"),
            InlineKeyboardButton("⏸️ 1 Week", callback_data="notif_pause_set_7d"),
        ],
        [
            InlineKeyboardButton("⏸️ 2 Weeks", callback_data="notif_pause_set_14d"),
            InlineKeyboardButton("⏸️ Indefinitely", callback_data="notif_pause_set_forever"),
        ],
        [
            InlineKeyboardButton("🔙 Back to Notifications", callback_data="settings_notifications")
        ]
    ])
