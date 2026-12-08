"""
Helper utilities — shared across handlers and services.
"""
import re
import hashlib

from datetime import datetime, timezone

PAID_PLANS = ("pro", "proplus", "premium")
# Trial users intentionally receive instant career-page alerts alongside paid Pro users.
INSTANT_ALERT_ELIGIBLE_PLANS = ("pro", "trial", "proplus", "premium")


def is_paid_plan(plan: str | None) -> bool:
    """Return True if the plan string is an active paid tier (excludes free and trial)."""
    return (plan or "free") in PAID_PLANS


def format_tracked_companies_count(tracked_count: int | str | None = None) -> str:
    """Format verified tracked company count accurately without inflating numbers below 500."""
    if isinstance(tracked_count, int):
        return str(tracked_count) if tracked_count > 0 else "curated"
    if isinstance(tracked_count, str) and tracked_count.strip().isdigit():
        val = int(tracked_count.strip())
        return str(val) if val > 0 else "curated"
    return "curated"


def get_effective_plan(user: dict) -> str:
    """Returns effective plan considering trial and subscription expiry."""
    if not user:
        return "free"
    plan = user.get("plan", "free")
    
    # 1. Paid / Active Pro plans take precedence
    if plan in ("pro", "proplus", "premium"):
        plan_expires = user.get("plan_expires_at")
        if plan_expires:
            if hasattr(plan_expires, "tzinfo") and plan_expires.tzinfo is None:
                plan_expires = plan_expires.replace(tzinfo=timezone.utc)
            if plan_expires <= datetime.now(timezone.utc):
                return "free"
        return plan

    # 2. Trial plan
    is_trial = user.get("is_trial", False) or plan == "trial"
    if is_trial:
        trial_expires = user.get("trial_expires_at")
        if trial_expires:
            if hasattr(trial_expires, "tzinfo") and trial_expires.tzinfo is None:
                trial_expires = trial_expires.replace(tzinfo=timezone.utc)
            if trial_expires <= datetime.now(timezone.utc):
                return "free"
        return "trial"

    return "free"
def escape_md(text: str) -> str:
    """
    Escape special characters for Telegram MarkdownV2.
    Characters to escape: _ * [ ] ( ) ~ ` > # + - = | { } . !
    """
    if not text:
        return ""
    special_chars = r"_*[]()~`>#+-=|{}.!"
    escaped = ""
    for char in str(text):
        if char in special_chars:
            escaped += f"\\{char}"
        else:
            escaped += char
    return escaped


def detect_portal_type(url: str) -> str:
    """Detect if a job URL is from a supported auto-apply portal."""
    if not url:
        return "other"
    url_lower = url.lower()
    if "boards.greenhouse.io" in url_lower or "greenhouse.io" in url_lower:
        return "greenhouse"
    if "jobs.lever.co" in url_lower or "lever.co" in url_lower:
        return "lever"
    if "apply.workable.com" in url_lower or "workable.com" in url_lower:
        return "workable"
    return "other"


def normalize_job_url(url: str) -> str:
    """Normalize a URL for deduplication by stripping scheme, www, query params, and trailing slashes."""
    if not url:
        return ""
    
    # Remove http:// or https://
    url = re.sub(r"^https?://", "", url.strip(), flags=re.IGNORECASE)
    
    # Remove www.
    if url.lower().startswith("www."):
        url = url[4:]
        
    # Remove query params
    if "?" in url:
        url = url.split("?")[0]
        
    # Remove trailing slashes
    url = url.rstrip("/")
    
    return url


def hash_url(url: str) -> str:
    """Generate MD5 hash of a URL for deduplication."""
    return hashlib.md5(url.strip().lower().encode()).hexdigest()


def format_salary(salary_str: str | None) -> str:
    """Normalize salary display."""
    if not salary_str:
        return ""
    return salary_str.strip()


# Plan hierarchy for access checks
PLAN_LEVELS = {
    "free": 0,
    "pro": 1,
    "proplus": 2,
    "premium": 3,
}


def check_plan_access(user_plan: str, required_plan: str) -> bool:
    """Check if user's plan level meets the required minimum."""
    user_level = PLAN_LEVELS.get(user_plan, 0)
    required_level = PLAN_LEVELS.get(required_plan, 0)
    return user_level >= required_level


def get_plan_limits(plan: str) -> dict:
    """Get feature limits for a given plan."""
    limits = {
        "free": {
            "jobs_per_day": 5,
            "cover_letters_per_month": 3,
            "auto_applies_per_day": 0,
            "saved_jobs_max": 10,
            "quality_mode": False,
            "ats_analyzer": False,
            "salary_insights": False,
        },
        "pro": {
            "jobs_per_day": 20,
            "cover_letters_per_month": 999999,  # unlimited
            "auto_applies_per_day": 0,
            "saved_jobs_max": 50,
            "quality_mode": False,
            "ats_analyzer": False,
            "salary_insights": False,
        },
        "proplus": {
            "jobs_per_day": 20,
            "cover_letters_per_month": 999999,
            "auto_applies_per_day": 0,
            "saved_jobs_max": 50,
            "quality_mode": True,
            "ats_analyzer": True,
            "salary_insights": True,
        },
        "premium": {
            "jobs_per_day": 20,
            "cover_letters_per_month": 999999,
            "auto_applies_per_day": 10,
            "saved_jobs_max": 100,
            "quality_mode": True,
            "ats_analyzer": True,
            "salary_insights": True,
        },
    }
    return limits.get(plan, limits["free"])


def split_name(full_name: str) -> tuple[str, str]:
    """Split a full name into first and last name."""
    parts = full_name.strip().split(maxsplit=1)
    first = parts[0] if parts else ""
    last = parts[1] if len(parts) > 1 else ""
    return first, last


def normalize_skills(skills: list[str]) -> list[str]:
    """
    Normalize a list of skills to standard casing/naming for better DB matching.
    e.g., 'node' -> 'node.js', 'js' -> 'javascript'.
    """
    mapping = {
        "node": "node.js",
        "nodejs": "node.js",
        "js": "javascript",
        "ts": "typescript",
        "reactjs": "react",
        "react.js": "react",
        "vuejs": "vue",
        "vue.js": "vue",
        "next": "next.js",
        "nextjs": "next.js",
        "mongodb": "mongoDB",
        "mongo": "mongoDB",
        "postgres": "postgresql",
        "pgsql": "postgresql",
        "mysql": "mySQL",
        "expressjs": "express",
        "html5": "html",
        "css3": "css",
        "tailwind css": "tailwind",
        "tailwindcss": "tailwind",
        "graphql": "graphQL",
        "redis": "redis"
    }

    normalized = []
    for skill in skills:
        cleaned = skill.strip().lower()
        if not cleaned:
            continue
        # Apply mapping or title case default
        mapped = mapping.get(cleaned)
        if mapped:
            normalized.append(mapped)
        else:
            normalized.append(cleaned.title())

    # Return unique normalized skills
    return list(dict.fromkeys(normalized))


def get_base_url() -> str:
    """Get the public base URL of the bot app (supports settings.WEBHOOK_URL and Railway env vars)."""
    import os
    from urllib.parse import urlparse
    from config import settings

    raw = settings.WEBHOOK_URL or os.getenv("RAILWAY_PUBLIC_DOMAIN") or os.getenv("RAILWAY_STATIC_URL") or ""
    if not raw:
        return ""
    if not raw.startswith("http://") and not raw.startswith("https://"):
        raw = f"https://{raw}"
    parsed = urlparse(raw.rstrip("/"))
    return f"{parsed.scheme}://{parsed.netloc}"


DATETIME_PROVIDERS = frozenset({"GREENHOUSE", "LEVER", "ASHBY", "APPLE", "GOOGLE", "SMARTRECRUITERS"})


def format_job_freshness(
    posted_at,
    first_seen_at=None,
    precision: str | None = None,
    source_provider: str | None = None,
    now_utc=None,
    short: bool = False,
) -> str:
    """
    Single authoritative freshness formatter across Instant Alerts, Weekly Samples, and Digest.
    Returns raw unescaped text (caller escapes once with escape_md() for MarkdownV2).
    """
    from datetime import datetime, timezone
    from zoneinfo import ZoneInfo

    ist = ZoneInfo("Asia/Kolkata")
    if now_utc is None:
        now_utc = datetime.now(timezone.utc)
    elif now_utc.tzinfo is None:
        now_utc = now_utc.replace(tzinfo=timezone.utc)

    def _to_utc(val):
        if val is None:
            return None
        if isinstance(val, str):
            try:
                val = datetime.fromisoformat(val.replace("Z", "+00:00"))
            except Exception:
                return None
        if val.tzinfo is None:
            val = val.replace(tzinfo=timezone.utc)
        return val

    posted_utc = _to_utc(posted_at)
    if posted_utc is None:
        return "Detected just now"

    seen_utc = _to_utc(first_seen_at)
    if precision in ("date", "datetime"):
        effective_precision = precision
    elif (source_provider or "").upper() in DATETIME_PROVIDERS:
        effective_precision = "datetime"
    else:
        effective_precision = "date"

    if effective_precision == "date":
        posted_ist = posted_utc.astimezone(ist)
        now_ist = now_utc.astimezone(ist)
        is_recent_discovery = (
            seen_utc is not None and 0 <= (now_utc - seen_utc).total_seconds() <= 7200
        )

        if posted_ist.date() == now_ist.date():
            base = "Today" if short else "Posted Today"
        else:
            date_label = f"{posted_ist.strftime('%b')} {posted_ist.day}"
            base = date_label if short else f"Posted {date_label}"

        if is_recent_discovery and not short:
            return f"{base} · detected just now"
        return base

    mins_ago = max(0, int((now_utc - posted_utc).total_seconds() / 60))
    if mins_ago < 60:
        rel = f"{mins_ago} min ago" if mins_ago > 0 else "just now"
    elif mins_ago < 24 * 60:
        rel = f"{mins_ago // 60}h ago"
    else:
        rel = f"{mins_ago // (24 * 60)}d ago"

    if short:
        return "Just now" if rel == "just now" else rel
    return f"Posted {rel}" if rel != "just now" else "Posted just now"
