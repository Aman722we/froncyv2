"""
CRUD operations for manually curated jobs.
"""
from datetime import date, datetime, timedelta, timezone
import time
from loguru import logger
from db.connection import get_pool
from utils.constants import ROLE_KEYWORDS, resolve_user_stream, compute_role_alignment

# ── High-Performance In-Memory Cache (Genius System Design) ────────────────
# Caches the active manual jobs pool and active count for 60 seconds.
# Slashes database network round trips and serialization overhead from ~200ms to 0ms.
_JOBS_CACHE_TTL = 60.0  # seconds
_active_jobs_cache: dict[tuple, tuple[float, list[dict]]] = {}
_active_count_cache: tuple[float, int] | None = None
_preview_jobs_cache: tuple[float, list[dict]] | None = None
_browse_user_cache: dict[tuple, tuple[float, list[dict]]] = {}
_jobs_cache_version: int = 0

def invalidate_jobs_cache():
    """Clear in-memory cache when jobs are added, deactivated, or cleaned up."""
    global _active_jobs_cache, _active_count_cache, _preview_jobs_cache, _browse_user_cache, _jobs_cache_version
    _active_jobs_cache.clear()
    _active_count_cache = None
    _preview_jobs_cache = None
    _browse_user_cache.clear()
    _jobs_cache_version += 1


async def add_manual_job(data: dict) -> int:
    """
    Insert a new manually curated job.
    data keys: title, company, url, location, salary, job_type, duration,
               skills (list[str]), min_yoe (int), eligible_batches (list[int]),
               added_by (int telegram_id), posted_at (datetime optional)
    Returns: new job ID
    """
    company_name = (data.get("company") or "").strip()
    company_id = data.get("company_id")

    pool = get_pool()
    async with pool.acquire() as conn:
        if not company_id and company_name and company_name != "Unknown":
            # Link to existing company or insert canonical company
            c_row = await conn.fetchrow("SELECT id FROM companies WHERE lower(name) = lower($1)", company_name)
            if c_row:
                company_id = c_row["id"]
            else:
                ins_row = await conn.fetchrow(
                    "INSERT INTO companies (name, is_active) VALUES ($1, TRUE) ON CONFLICT (name) DO UPDATE SET name = EXCLUDED.name RETURNING id",
                    company_name,
                )
                if ins_row:
                    company_id = ins_row["id"]

        row = await conn.fetchrow(
            """
            INSERT INTO manual_jobs (
                title, company, url, location, salary, job_type, duration,
                skills, min_yoe, eligible_batches, added_by, posted_at,
                hm_name, hm_role, hm_linkedin, hm_email, company_id
            ) VALUES ($1,$2,$3,$4,$5,$6,$7,$8,$9,$10,$11,$12,$13,$14,$15,$16,$17)
            RETURNING id
            """,
            data["title"],
            data["company"],
            data["url"],
            data.get("location"),
            data.get("salary"),
            data.get("job_type", "fulltime"),
            data.get("duration"),
            [s.lower() for s in data.get("skills", [])],
            data.get("min_yoe", 0),
            data.get("eligible_batches", []),
            data.get("added_by"),
            data.get("posted_at") or datetime.now(timezone.utc),
            data.get("hm_name"),
            data.get("hm_role"),
            data.get("hm_linkedin"),
            data.get("hm_email"),
            company_id,
        )
        job_id = row["id"]
        invalidate_jobs_cache()
        logger.info(f"Manual job added: ID={job_id} — {data['title']} @ {data['company']} (company_id={company_id})")
        return job_id


async def get_manual_jobs(
    skills: list[str] | None = None,
    location: str = "both",
    limit: int = 20,
    offset: int = 0,
) -> list[dict]:
    """
    Fetch ALL active manual jobs, sorted newest first.
    Admin-curated jobs are always shown to every user regardless of skills or location.
    Match scoring is handled in Python separately.
    Cached in-memory for 60 seconds to provide instant response times.
    """
    cache_key = (limit, offset)
    now = time.monotonic()
    if cache_key in _active_jobs_cache:
        ts, cached_data = _active_jobs_cache[cache_key]
        if now - ts < _JOBS_CACHE_TTL:
            return [dict(j) for j in cached_data]

    pool = get_pool()
    async with pool.acquire() as conn:
        rows = await conn.fetch(
            """
            SELECT m.*, COALESCE(c.is_aggregator, FALSE) AS is_aggregator
            FROM manual_jobs m
            LEFT JOIN companies c ON m.company_id = c.id
            WHERE m.is_active = TRUE
            ORDER BY m.posted_at DESC
            LIMIT $1 OFFSET $2
            """,
            limit,
            offset,
        )

        result = []
        for row in rows:
            d = dict(row)
            d["is_manual"] = True
            result.append(d)
        
        _active_jobs_cache[cache_key] = (now, result)
        return [dict(j) for j in result]


def _select_digest_candidates_sync(
    user: dict,
    all_jobs: list[dict],
    excluded_ids: set[int],
    active_follows: set[int],
    now_utc: datetime,
    max_age_days: float,
    min_role_alignment: int,
    min_score: int,
) -> dict:
    """
    Pure CPU pipeline for RFC-015 Release 1 digest filtering & scoring (runs off event loop).
    Applies: age -> aggregator exclusion -> location_pref -> role alignment -> score floor ->
    push suppression (YOE + creative + title-tech) -> 3d/seen dedupe -> sort.
    Does NOT mutate input job dicts.
    """
    from datetime import timedelta
    from utils.messages import compute_manual_job_match
    from utils.geo_classifier import matches_user_location_pref
    from services.career_sync import should_suppress_push_alert

    stats = {
        "raw": len(all_jobs),
        "after_age": 0,
        "after_agg": 0,
        "after_loc": 0,
        "after_role": 0,
        "after_score": 0,
        "after_suppress": 0,
        "after_dedupe": 0,
    }
    user_role_info = resolve_user_stream(user.get("role_pref") or "other", user.get("skills") or [])
    user_loc_pref = user.get("location_pref")
    kept: list[dict] = []

    for job in all_jobs:
        posted = job.get("posted_at")
        if posted is not None:
            if posted.tzinfo is None:
                posted = posted.replace(tzinfo=timezone.utc)
            if (now_utc - posted).total_seconds() / 86400.0 > max_age_days:
                continue
        stats["after_age"] += 1

        if job.get("is_aggregator") is True and job.get("company_id") not in active_follows:
            continue
        stats["after_agg"] += 1

        if not matches_user_location_pref(user_loc_pref, job):
            continue
        stats["after_loc"] += 1

        if user_role_info["stream"] != "other" and compute_role_alignment(user_role_info, job) < min_role_alignment:
            continue
        stats["after_role"] += 1

        match = compute_manual_job_match(user, job)
        score = match.get("score", 0)
        if score < min_score:
            continue
        stats["after_score"] += 1

        if should_suppress_push_alert(user, job, match, active_follows):
            continue
        stats["after_suppress"] += 1

        if job["id"] in excluded_ids:
            continue
        stats["after_dedupe"] += 1

        jc = dict(job)
        jc["_match_score"] = score
        jc["_is_followed"] = bool(jc.get("company_id") and jc.get("company_id") in active_follows)
        kept.append(jc)

    kept.sort(
        key=lambda j: (
            1 if j.get("_is_followed") else 0,
            j.get("_match_score", 0),
            j.get("posted_at") or now_utc,
        ),
        reverse=True,
    )

    cutoff_24h = now_utc - timedelta(hours=24)
    matched_new_24h = 0
    for j in kept:
        ts = j.get("first_seen_at") or j.get("posted_at")
        if ts is not None:
            if ts.tzinfo is None:
                ts = ts.replace(tzinfo=timezone.utc)
            if ts >= cutoff_24h:
                matched_new_24h += 1

    return {"jobs": kept, "stats": stats, "matched_new_24h": matched_new_24h}


async def get_digest_candidates(
    user: dict,
    seen_job_ids: list[int] | None = None,
    exclude_sent_within_days: int = 3,
    user_follows: set[int] | None = None,
    bot_id: int = 1,
    now_utc: datetime | None = None,
) -> dict:
    """
    RFC-015 gated Digest selector: pulls top 250 active jobs (joined with companies),
    applies all Release 1 quality gates off the event loop, and returns sorted eligible
    candidates plus gate telemetry counts and post-dedupe matched_new_24h count.
    """
    import asyncio
    from config import settings

    effective_bot_id = user.get("bot_id") or bot_id
    all_jobs, recent_sent = await asyncio.gather(
        get_manual_jobs(limit=250, offset=0),
        get_recently_sent_jobs(user.get("telegram_id"), days=exclude_sent_within_days, bot_id=effective_bot_id),
    )
    if not all_jobs:
        empty_stats = {
            "raw": 0, "after_age": 0, "after_agg": 0, "after_loc": 0,
            "after_role": 0, "after_score": 0, "after_suppress": 0, "after_dedupe": 0,
        }
        return {"jobs": [], "stats": empty_stats, "matched_new_24h": 0}

    excluded_ids = (set(recent_sent) if recent_sent else set()) | (set(seen_job_ids) if seen_job_ids else set())
    active_follows = set(user_follows) if user_follows else set()
    ref_now = now_utc or datetime.now(timezone.utc)

    return await asyncio.to_thread(
        _select_digest_candidates_sync,
        user,
        all_jobs,
        excluded_ids,
        active_follows,
        ref_now,
        float(settings.JOB_INGEST_MAX_AGE_DAYS),
        int(settings.DIGEST_MIN_ROLE_ALIGNMENT),
        int(settings.DIGEST_MIN_SCORE),
    )


async def get_personalized_manual_jobs(
    user: dict, 
    seen_job_ids: list[int] = None, 
    limit: int = 12,
    exclude_sent_within_days: int = None,
    max_age_days: int = None,
    ignore_role_filter: bool = False,
    bot_id: int = 1,
    for_digest: bool = False,
    user_follows: set[int] | None = None,
) -> list[dict]:
    """
    Fetch active manual jobs, score and rank them for a user.
    When for_digest=True and settings.DIGEST_QUALITY_GATES is enabled, uses the strict
    RFC-015 Release 1 digest pipeline (no aggregator spam, no <45 padding).
    Browse (/jobs) and flag-off runs retain existing broad selection behavior.
    """
    from config import settings
    if for_digest and getattr(settings, "DIGEST_QUALITY_GATES", False):
        res = await get_digest_candidates(
            user=user,
            seen_job_ids=seen_job_ids,
            exclude_sent_within_days=3 if exclude_sent_within_days is None else exclude_sent_within_days,
            user_follows=user_follows,
            bot_id=bot_id,
        )
        return res["jobs"][:limit]

    if seen_job_ids is None:
        seen_job_ids = []

    effective_bot_id = user.get("bot_id") or bot_id

    import asyncio
    pool_limit = min(1000, max(600, limit * 3))
    tasks = [get_manual_jobs(limit=pool_limit, offset=0)]
    
    if exclude_sent_within_days is not None:
        tasks.append(get_recently_sent_jobs(user.get("telegram_id"), days=exclude_sent_within_days, bot_id=effective_bot_id))
        
    results = await asyncio.gather(*tasks)
    all_jobs = results[0]
    
    if not all_jobs:
        return []
        
    from datetime import date, datetime, timedelta, timezone
    now = datetime.now(timezone.utc)
    
    # 1. Age Filter (10-Day Expiry)
    if max_age_days is not None:
        valid_jobs = []
        for j in all_jobs:
            posted = j.get("posted_at")
            if posted:
                if posted.tzinfo is None:
                    posted = posted.replace(tzinfo=timezone.utc)
                if (now - posted).days <= max_age_days:
                    valid_jobs.append(j)
        all_jobs = valid_jobs
        if not all_jobs:
            return []

    # 2. ROLE FILTER: Keep only jobs matching the user's selected role stream
    filtered_jobs = all_jobs
    if not ignore_role_filter:
        user_role_info = resolve_user_stream(user.get("role_pref") or "other", user.get("skills") or [])
        
        def is_role_match(job: dict) -> bool:
            """Return True if the job matches the user's selected role stream."""
            if user_role_info["stream"] == "other":
                return True
            # Require alignment score >= 40 (Neutral Title + Domain Skills, Multi-Stream, or Explicit Match)
            return compute_role_alignment(user_role_info, job) >= 40

        filtered_jobs = [j for j in all_jobs if is_role_match(j)]
        if not filtered_jobs:
            return []

    from utils.messages import compute_manual_job_match

    for job in filtered_jobs:
        details = compute_manual_job_match(user, job)
        job["_match_score"] = details["score"]

    # Sort candidate jobs by score (DESC), then by posted date (DESC)
    filtered_jobs.sort(key=lambda j: (j["_match_score"], j.get("posted_at") or now), reverse=True)

    # 3. Deduplication & Cooldown with Graceful Fallback
    # Identify jobs sent recently or already seen on this bot
    recently_sent_ids = set(results[1]) if (exclude_sent_within_days is not None and len(results) > 1 and results[1]) else set()
    seen_ids = set(seen_job_ids) if seen_job_ids else set()
    excluded_ids = recently_sent_ids | seen_ids

    # Candidate fresh jobs (neither recently sent nor seen)
    fresh_jobs = [j for j in filtered_jobs if j["id"] not in excluded_ids]

    if len(fresh_jobs) >= limit:
        return fresh_jobs[:limit]

    # If fresh jobs alone don't fill the limit (e.g. repeated daily feed views or high activity),
    # prioritize all fresh jobs first, then backfill with the highest-matching active role jobs
    selected = list(fresh_jobs)
    selected_ids = {j["id"] for j in selected}
    for j in filtered_jobs:
        if len(selected) >= limit:
            break
        if j["id"] not in selected_ids:
            selected.append(j)
            selected_ids.add(j["id"])

    return selected[:limit]





def _compute_browse_fit_label(
    user_stream: str,
    user_yoe: int,
    job: dict,
    match: dict,
    ignore_role_filter: bool = False,
) -> str | None:
    """Return a concise fit label ('Different stream', 'Stretch', or 'Partial fit') for Browse UI, or None."""
    role_pct = int(match.get("role_pct", 0) or 0)
    score = int(match.get("score", 0) or 0)
    min_yoe = int(job.get("min_yoe") or job.get("experience_required") or 0)

    if not ignore_role_filter and user_stream != "other" and role_pct < 40:
        return "Different stream"

    if min_yoe - user_yoe >= 2:
        return "Stretch"

    if score < 45:
        return "Partial fit"

    return None


def _is_mts_technical_title(title: str) -> bool:
    """Detect Member of Technical Staff / MTS variants that dev_title_allowlist omits."""
    import re
    t = (title or "").lower()
    return bool(re.search(r"\b(member of technical staff|mts|smts|pmts|lmts|principal member)\b", t))


def _select_browse_candidates_sync(
    user: dict,
    all_jobs: list[dict],
    user_mutes: set[int],
    user_follows: set[int],
    now_utc: datetime,
    max_age_days: int = 14,
    ignore_role_filter: bool = False,
    include_different_stream: bool = False,
    max_different_stream_tail: int = 25,
) -> list[dict]:
    """
    Pure CPU soft-ranking pipeline for Browse (/jobs) behind BROWSE_SOFT_RANKING.
    Hard-blocks only: age > retention, visibility/mutes, foreign geo, and hard domain/non-tech vetoes.
    Orders true stream matches (role_pct >= 65) ahead of neutral-only overlap (role_pct == 40)
    and Different stream (< 40), keeping different-stream hidden unless requested via All Streams.
    """
    from utils.constants import _ROLE_RULES, STREAM_TAXONOMY, compile_token_pattern
    from utils.geo_classifier import matches_user_location_pref
    from utils.messages import compute_manual_job_match
    from utils.visibility import is_job_visible_to_user

    user_exp_raw = str(user.get("experience_level", "0")).strip()
    u_map = {"0": 0, "1": 1, "2": 2, "2_plus": 3, "3_5": 4, "5_plus": 6, "5+": 6}
    user_yoe = int(user_exp_raw) if user_exp_raw.isdigit() else u_map.get(user_exp_raw, 0)

    user_role_info = resolve_user_stream(user.get("role_pref") or "other", user.get("skills") or [])
    user_stream = user_role_info["stream"]
    loc_pref = user.get("location_pref")
    kept_primary: list[dict] = []
    kept_diff_stream: list[dict] = []

    for job in all_jobs:
        posted = job.get("posted_at")
        if posted is not None:
            if posted.tzinfo is None:
                posted = posted.replace(tzinfo=timezone.utc)
            if (now_utc - posted).days > max_age_days:
                continue

        if not is_job_visible_to_user(user, job, user_mutes, user_follows, context="browse", now_utc=now_utc):
            continue

        if not matches_user_location_pref(loc_pref, job):
            continue

        match = compute_manual_job_match(user, job)
        role_pct = int(match.get("role_pct", 0) or 0)
        score = int(match.get("score", 0) or 0)

        # Keep hard vetoes hard: non-engineering titles, QA vs Dev, Data Eng vs ML, opposing domains.
        # Rescues Member of Technical Staff / MTS titles using stream skill overlap (without touching Digest rules).
        if not ignore_role_filter and user_stream != "other" and role_pct == 0:
            title_raw = job.get("title") or ""
            is_mts = _is_mts_technical_title(title_raw)
            is_blocked = any(compile_token_pattern(b).search(title_raw) for b in _ROLE_RULES["engineering_word_blocklist"])
            is_qa_title = any(compile_token_pattern(t).search(title_raw) for t in STREAM_TAXONOMY["qa"]["titles"])
            if is_mts and not is_blocked and not (is_qa_title and user_stream != "qa"):
                job_skills_l = [str(s).lower().strip() for s in (job.get("skills") or []) if s]
                job_desc_l = (job.get("description") or "").lower()
                core_hits = sum(
                    1 for cs in STREAM_TAXONOMY.get(user_stream, {}).get("core_skills", [])
                    if any(compile_token_pattern(cs).search(s) for s in job_skills_l) or (job_desc_l and compile_token_pattern(cs).search(job_desc_l))
                )
                if core_hits >= 2:
                    role_pct = 85
                elif core_hits == 1:
                    role_pct = 70
                elif any(
                    compile_token_pattern(ns).search(s)
                    for ns in STREAM_TAXONOMY.get(user_stream, {}).get("neutral_skills", [])
                    for s in job_skills_l
                ):
                    role_pct = 40
                else:
                    role_pct = 20
                match = {**match, "role_pct": role_pct}
            else:
                continue

        is_diff_stream = (not ignore_role_filter and user_stream != "other" and role_pct < 40)
        if is_diff_stream and not include_different_stream:
            continue

        jc = dict(job)
        jc["_match_score"] = score
        jc["_role_pct"] = role_pct
        min_yoe_val = int(jc.get("min_yoe") or jc.get("experience_required") or 0)
        jc["_realistic_yoe"] = 1 if (min_yoe_val - user_yoe < 3) else 0
        # Core/title stream fit (role_pct >= 65) beats neutral-only overlap (40), which beats < 40;
        # avoid letting <40% Partial-fit/zero-skill noise jump ahead of real 45% stream matches.
        jc["_non_noise_score"] = 1 if score >= 40 else 0
        jc["_stream_tier"] = 2 if role_pct >= 65 else (1 if role_pct >= 40 else 0)
        jc["_is_followed"] = bool(jc.get("company_id") and jc.get("company_id") in user_follows)
        jc["_browse_label"] = _compute_browse_fit_label(
            user_stream=user_stream,
            user_yoe=user_yoe,
            job=jc,
            match=match,
            ignore_role_filter=ignore_role_filter,
        )
        if is_diff_stream:
            kept_diff_stream.append(jc)
        else:
            kept_primary.append(jc)

    def _sort_key(j: dict) -> tuple:
        return (
            1 if (not j.get("is_aggregator") or j.get("_is_followed")) else 0,
            j.get("_stream_tier", 0),
            j.get("_non_noise_score", 0),
            j.get("_realistic_yoe", 1),
            j.get("_match_score", 0),
            j.get("_role_pct", 0),
            1 if j.get("_is_followed") else 0,
            j.get("posted_at") or now_utc,
        )

    kept_primary.sort(key=_sort_key, reverse=True)
    if include_different_stream and kept_diff_stream:
        kept_diff_stream.sort(key=_sort_key, reverse=True)
        return kept_primary + kept_diff_stream[:max_different_stream_tail]
    return kept_primary


async def get_browse_candidates(
    user: dict,
    max_age_days: int = 14,
    pool_limit: int = 600,
    ignore_role_filter: bool = False,
    include_different_stream: bool = False,
    filter_key: str = "",
    user_mutes: set[int] | None = None,
    user_follows: set[int] | None = None,
    now_utc: datetime | None = None,
) -> list[dict]:
    """Fetch fresh active pool and run off-loop soft-ranked Browse candidate selection with 60s per-user cache."""
    import asyncio

    mutes_set = set(user_mutes) if user_mutes else set()
    follows_set = set(user_follows) if user_follows else set()
    skills_key = tuple(sorted(str(s).lower().strip() for s in (user.get("skills") or []) if s))
    cache_key = (
        user.get("telegram_id"),
        user.get("bot_id", 1),
        (user.get("role_pref") or "fullstack").lower(),
        str(user.get("experience_level") or "0"),
        (user.get("location_pref") or "all").lower(),
        skills_key,
        bool(ignore_role_filter),
        bool(include_different_stream),
        str(filter_key or ""),
        frozenset(mutes_set),
        frozenset(follows_set),
        int(max_age_days),
        int(pool_limit),
        _jobs_cache_version,
    )
    now_mono = time.monotonic()
    if cache_key in _browse_user_cache:
        ts, cached_list = _browse_user_cache[cache_key]
        if now_mono - ts < _JOBS_CACHE_TTL:
            return [dict(j) for j in cached_list]

    all_jobs = await get_manual_jobs(limit=pool_limit, offset=0)
    if not all_jobs:
        return []
    ref_now = now_utc or datetime.now(timezone.utc)
    result = await asyncio.to_thread(
        _select_browse_candidates_sync,
        user,
        all_jobs,
        mutes_set,
        follows_set,
        ref_now,
        int(max_age_days),
        ignore_role_filter,
        include_different_stream,
    )
    if len(_browse_user_cache) >= 500:
        _browse_user_cache.clear()
    _browse_user_cache[cache_key] = (now_mono, result)
    return [dict(j) for j in result]


async def count_manual_jobs(max_age_days: int | None = None) -> int:
    """Return count of active manual jobs within retention window (for pagination/footer). Cached 60s."""
    from config import settings
    age_limit = int(settings.JOB_RETENTION_DAYS if max_age_days is None else max_age_days)
    global _active_count_cache
    now = time.monotonic()
    if _active_count_cache and (now - _active_count_cache[0] < _JOBS_CACHE_TTL):
        return _active_count_cache[1]

    pool = get_pool()
    async with pool.acquire() as conn:
        row = await conn.fetchrow(
            """
            SELECT COUNT(*) AS cnt
            FROM manual_jobs
            WHERE is_active = TRUE
              AND (posted_at IS NULL OR posted_at >= NOW() - make_interval(days => $1::int))
            """,
            age_limit,
        )
        cnt = row["cnt"] if row else 0
        _active_count_cache = (now, cnt)
        return cnt


async def get_seen_jobs(telegram_id: int, bot_id: int = 1) -> list[int]:
    """Get a list of job IDs the user has already seen on this bot."""
    pool = get_pool()
    async with pool.acquire() as conn:
        rows = await conn.fetch("SELECT job_id FROM user_seen_jobs WHERE telegram_id = $1 AND bot_id = $2", telegram_id, bot_id)
        return [r["job_id"] for r in rows]

async def mark_jobs_seen(telegram_id: int, job_ids: list[int], bot_id: int = 1) -> None:
    """Mark a list of job IDs as seen by the user on this bot."""
    if not job_ids:
        return
    pool = get_pool()
    async with pool.acquire() as conn:
        # Insert ignoring conflicts
        query = """
            INSERT INTO user_seen_jobs (telegram_id, job_id, bot_id)
            VALUES ($1, $2, $3)
            ON CONFLICT (telegram_id, job_id, bot_id) DO NOTHING
        """
        await conn.executemany(query, [(telegram_id, jid, bot_id) for jid in job_ids])

async def get_recently_sent_jobs(
    telegram_id: int,
    days: int = 3,
    bot_id: int = 1,
    include_sources: tuple[str, ...] | None = None,
) -> list[int]:
    """Get jobs sent to this user within the last X days on this bot.

    By default, excludes 'onb_preview' entries so onboarding previews do not suppress
    the user's first Daily Feed or Browse results. Pass include_sources explicitly to
    query specific log sources (e.g. ('feed', 'onb_preview')).
    """
    if not telegram_id:
        return []
    pool = get_pool()
    async with pool.acquire() as conn:
        if include_sources:
            query = """
                SELECT DISTINCT job_id FROM jobs_sent_log
                WHERE telegram_id = $1
                  AND bot_id = $2
                  AND sent_at >= NOW() - INTERVAL '1 day' * $3
                  AND COALESCE(source, 'feed') = ANY($4::text[])
            """
            rows = await conn.fetch(query, telegram_id, bot_id, days, list(include_sources))
        else:
            query = """
                SELECT DISTINCT job_id FROM jobs_sent_log
                WHERE telegram_id = $1
                  AND bot_id = $2
                  AND sent_at >= NOW() - INTERVAL '1 day' * $3
                  AND COALESCE(source, 'feed') <> 'onb_preview'
            """
            rows = await conn.fetch(query, telegram_id, bot_id, days)
        return [r["job_id"] for r in rows]

async def log_jobs_sent(
    telegram_id: int,
    job_ids: list[int],
    bot_id: int = 1,
    source: str = "feed",
) -> None:
    """Log that these jobs were sent to track cooldowns on this bot."""
    if not job_ids or not telegram_id:
        return
    pool = get_pool()
    async with pool.acquire() as conn:
        query = """
            INSERT INTO jobs_sent_log (telegram_id, job_id, bot_id, source)
            VALUES ($1, $2, $3, $4)
        """
        await conn.executemany(query, [(telegram_id, jid, bot_id, source) for jid in job_ids])


IST = timezone(timedelta(hours=5, minutes=30))
DAILY_FEED_RESET_HOUR_IST = 9


def get_daily_edition_window(now_utc: datetime | None = None) -> tuple[date, datetime, datetime]:
    """Return (edition_date, window_start_utc, next_reset_utc) for the fixed 9 AM -> 9 AM IST feed window."""
    ref = now_utc or datetime.now(timezone.utc)
    if ref.tzinfo is None:
        ref = ref.replace(tzinfo=timezone.utc)
    now_ist = ref.astimezone(IST)
    shifted_ist = now_ist - timedelta(hours=DAILY_FEED_RESET_HOUR_IST)
    edition_date = shifted_ist.date()
    start_ist = datetime(
        edition_date.year, edition_date.month, edition_date.day,
        DAILY_FEED_RESET_HOUR_IST, 0, 0, tzinfo=IST,
    )
    next_ist = start_ist + timedelta(days=1)
    return edition_date, start_ist.astimezone(timezone.utc), next_ist.astimezone(timezone.utc)


async def get_daily_feed_snapshot(
    telegram_id: int,
    bot_id: int = 1,
    now_utc: datetime | None = None,
) -> list[dict] | None:
    """Fetch today's fixed Daily Feed jobs in exact saved order, filtering out closed jobs.

    Returns None if no snapshot exists yet for the current 9 AM -> 9 AM IST edition window,
    or if every job in the saved snapshot was subsequently deactivated so fresh matches can be picked.
    """
    if not telegram_id:
        return None
    edition_date, _, _ = get_daily_edition_window(now_utc)
    try:
        pool = get_pool()
        async with pool.acquire() as conn:
            row = await conn.fetchrow(
                """
                SELECT job_ids FROM daily_feed_snapshots
                WHERE telegram_id = $1 AND bot_id = $2 AND edition_date = $3
                """,
                telegram_id,
                bot_id,
                edition_date,
            )
            if not row:
                return None
            saved_ids = [int(jid) for jid in (row.get("job_ids") or []) if jid is not None]
            if not saved_ids:
                return None

            job_rows = await conn.fetch(
                """
                SELECT m.*, COALESCE(c.is_aggregator, FALSE) AS is_aggregator
                FROM manual_jobs m
                LEFT JOIN companies c ON m.company_id = c.id
                WHERE m.id = ANY($1::int[])
                  AND m.is_active = TRUE
                """,
                saved_ids,
            )
    except Exception as e:
        logger.warning(f"Failed to read daily_feed_snapshot for user={telegram_id}: {e}")
        return None

    by_id: dict[int, dict] = {}
    for jr in job_rows:
        d = dict(jr)
        d["is_manual"] = True
        by_id[d["id"]] = d

    ordered = [by_id[jid] for jid in saved_ids if jid in by_id]
    return ordered if ordered else None


async def save_daily_feed_snapshot(
    telegram_id: int,
    job_ids: list[int],
    bot_id: int = 1,
    now_utc: datetime | None = None,
    overwrite: bool = False,
) -> None:
    """Persist today's Daily Feed job IDs for the current 9 AM -> 9 AM IST edition window."""
    clean_ids = [int(jid) for jid in (job_ids or []) if jid is not None]
    if not telegram_id or not clean_ids:
        return
    edition_date, _, _ = get_daily_edition_window(now_utc)
    conflict_action = (
        "DO UPDATE SET job_ids = EXCLUDED.job_ids, created_at = NOW()"
        if overwrite else
        "DO NOTHING"
    )
    try:
        pool = get_pool()
        async with pool.acquire() as conn:
            await conn.execute(
                f"""
                INSERT INTO daily_feed_snapshots (telegram_id, bot_id, edition_date, job_ids)
                VALUES ($1, $2, $3, $4)
                ON CONFLICT (telegram_id, bot_id, edition_date) {conflict_action}
                """,
                telegram_id,
                bot_id,
                edition_date,
                clean_ids,
            )
    except Exception as e:
        logger.warning(f"Failed to save daily_feed_snapshot for user={telegram_id}: {e}")




async def cleanup_old_manual_jobs(days: int = None) -> int:
    """Soft-delete manual jobs older than `days` days (default settings.JOB_RETENTION_DAYS)."""
    if days is None:
        from config import settings
        days = settings.JOB_RETENTION_DAYS
    pool = get_pool()
    async with pool.acquire() as conn:
        result = await conn.execute(
            """
            UPDATE manual_jobs 
            SET is_active = FALSE 
            WHERE is_active = TRUE AND posted_at < NOW() - make_interval(days => $1::int)
            """,
            int(days)
        )
        # Invalidate cache so newly deactivated jobs are excluded immediately
        invalidate_jobs_cache()
        # result is a string like "UPDATE 5"
        try:
            return int(result.split()[-1])
        except:
            return 0


async def get_manual_job_by_id(job_id: int) -> dict | None:
    """Get a single manual job by ID."""
    pool = get_pool()
    async with pool.acquire() as conn:
        row = await conn.fetchrow(
            "SELECT * FROM manual_jobs WHERE id = $1", job_id
        )
        if row:
            d = dict(row)
            d["is_manual"] = True
            return d
        return None


async def deactivate_manual_job(job_id: int) -> bool:
    """Soft-delete a manual job (sets is_active = FALSE)."""
    pool = get_pool()
    async with pool.acquire() as conn:
        result = await conn.execute(
            "UPDATE manual_jobs SET is_active = FALSE WHERE id = $1",
            job_id,
        )
        if result == "UPDATE 1":
            invalidate_jobs_cache()
            return True
        return False


async def list_manual_jobs_admin() -> list[dict]:
    """List all active manual jobs for admin review."""
    pool = get_pool()
    async with pool.acquire() as conn:
        rows = await conn.fetch(
            "SELECT id, title, company, job_type, posted_at, is_active FROM manual_jobs ORDER BY posted_at DESC LIMIT 50"
        )
        return [dict(row) for row in rows]


async def count_new_jobs_since(since_timestamp) -> dict:
    """Return count of new manual jobs added since `since_timestamp`.
    Also breaks them down by location type (remote vs onsite).
    Used for the 'Since your last visit' FOMO header in the daily feed."""
    from datetime import timezone
    pool = get_pool()
    async with pool.acquire() as conn:
        if since_timestamp is None:
            return {"total": 0, "remote": 0}

        # Ensure timezone-aware
        if hasattr(since_timestamp, 'tzinfo') and since_timestamp.tzinfo is None:
            since_timestamp = since_timestamp.replace(tzinfo=timezone.utc)

        total = await conn.fetchval(
            "SELECT COUNT(*) FROM manual_jobs WHERE is_active = TRUE AND posted_at > $1",
            since_timestamp
        )
        remote = await conn.fetchval(
            """SELECT COUNT(*) FROM manual_jobs
               WHERE is_active = TRUE AND posted_at > $1
               AND LOWER(location) LIKE '%remote%'""",
            since_timestamp
        )
        return {"total": int(total or 0), "remote": int(remote or 0)}


async def _get_active_career_preview_pool(limit: int = 150) -> list[dict]:
    """Return up to `limit` active CAREER_PAGE jobs posted in the last 7 days (60s TTL)."""
    global _preview_jobs_cache
    now_mono = time.monotonic()
    if _preview_jobs_cache is not None:
        ts, cached_rows = _preview_jobs_cache
        if (now_mono - ts) < _JOBS_CACHE_TTL:
            return [dict(j) for j in cached_rows]

    pool = get_pool()
    async with pool.acquire() as conn:
        rows = await conn.fetch(
            """
            SELECT m.*, COALESCE(c.is_aggregator, FALSE) AS is_aggregator
            FROM manual_jobs m
            LEFT JOIN companies c ON m.company_id = c.id
            WHERE m.is_active = TRUE
              AND m.source_type = 'CAREER_PAGE'
              AND m.posted_at >= NOW() - INTERVAL '7 days'
              AND COALESCE(c.is_aggregator, FALSE) = FALSE
            ORDER BY m.posted_at DESC
            LIMIT $1
            """,
            limit,
        )
    fresh_rows = []
    for r in rows:
        d = dict(r)
        d["is_manual"] = True
        fresh_rows.append(d)

    _preview_jobs_cache = (now_mono, fresh_rows)
    return [dict(j) for j in fresh_rows]


def _score_onboarding_preview_candidates(
    user: dict,
    pool_snapshot: list[dict],
    user_mutes: set[int],
    user_follows: set[int],
    now_utc: datetime | None = None,
    min_score: int = 45,
    max_results: int = 3,
) -> dict:
    """Pure synchronous scorer run in a worker thread on a copied pool snapshot.

    Never mutates input dicts; returns freshly copied job dicts plus bucketing & header metadata.
    Uses DIGEST_MIN_SCORE (45) floor plus geo and push-suppression safety so freshers see eligible
    stretch matches (e.g. 2-YOE capped at 45) without admitting foreign or senior roles.
    """
    from datetime import timedelta
    from services.career_sync import should_suppress_push_alert
    from utils.geo_classifier import matches_user_location_pref
    from utils.messages import compute_manual_job_match
    from utils.visibility import is_job_visible_to_user

    if now_utc is None:
        now_utc = datetime.now(timezone.utc)
    elif now_utc.tzinfo is None:
        now_utc = now_utc.replace(tzinfo=timezone.utc)

    def _to_utc(ts):
        if ts is None:
            return None
        if isinstance(ts, str):
            try:
                ts = datetime.fromisoformat(ts.replace("Z", "+00:00"))
            except Exception:
                return None
        if hasattr(ts, "tzinfo") and ts.tzinfo is None:
            return ts.replace(tzinfo=timezone.utc)
        return ts

    bucket_entries: dict[int, list[tuple[int, int, float, dict, float]]] = {0: [], 1: [], 2: []}
    max_age = timedelta(days=7)

    for job in pool_snapshot:
        # Strict provenance requirement: no silent fallback if source_type is missing or non-CAREER_PAGE
        if job.get("source_type") != "CAREER_PAGE":
            continue
        if job.get("is_active") is False:
            continue
        if job.get("is_aggregator") is True:
            continue
        if not is_job_visible_to_user(user, job, user_mutes, user_follows, context="browse", now_utc=now_utc):
            continue
        if not matches_user_location_pref(user.get("location_pref"), job):
            continue

        ref_ts = _to_utc(job.get("posted_at")) or _to_utc(job.get("first_seen_at"))
        if ref_ts is None:
            continue
        age_delta = now_utc - ref_ts
        if age_delta > max_age:
            continue
        age_seconds = max(0.0, age_delta.total_seconds())

        if age_seconds <= 86400:
            bucket = 0
        elif age_seconds <= 3 * 86400:
            bucket = 1
        else:
            bucket = 2

        match = compute_manual_job_match(user, job)
        if match.get("missing_title_tech"):
            continue
        if int(match.get("role_pct", 0) or 0) < 70:
            continue
        score = int(match.get("score", 0) or 0)
        if score < min_score:
            continue
        if should_suppress_push_alert(user, job, match, set()):
            continue

        is_followed = 1 if job.get("company_id") in user_follows else 0
        job_copy = {**job, "is_manual": True, "_preview_score": score}
        bucket_entries[bucket].append((score, is_followed, ref_ts.timestamp(), job_copy, age_seconds))

    selected: list[dict] = []
    bucket_counts = [0, 0, 0]
    old_count = 0

    for b_idx in (0, 1, 2):
        candidates = bucket_entries[b_idx]
        candidates.sort(key=lambda item: (item[0], item[1], item[2]), reverse=True)
        for score, _f, _ts, job_copy, age_seconds in candidates:
            if len(selected) >= max_results:
                break
            selected.append(job_copy)
            bucket_counts[b_idx] += 1
            if age_seconds > 3 * 86400:
                old_count += 1
        if len(selected) >= max_results:
            break

    n = len(selected)
    if n == 0:
        header_mode = "empty"
    elif (n >= 2 and old_count >= 2) or (n == 1 and old_count == 1):
        header_mode = "recent"
    else:
        header_mode = "live"

    return {
        "jobs": selected,
        "buckets": tuple(bucket_counts),
        "header_mode": header_mode,
    }


async def get_onboarding_preview_jobs(
    user: dict,
    bot_id: int = 1,
    now_utc: datetime | None = None,
) -> dict:
    """Return top 3 fresh-first (<=1d -> <=3d -> <=7d) CAREER_PAGE jobs for post-onboarding preview."""
    import asyncio
    from db.company_prefs import get_user_company_prefs
    from utils.helpers import get_effective_plan

    uid = user.get("telegram_id")
    effective_plan = get_effective_plan(user)
    is_pro = effective_plan in ("pro", "trial", "proplus", "premium")

    raw_pool = await _get_active_career_preview_pool(limit=150)
    # Snapshot list & copies on the event loop before offloading scoring to worker thread
    pool_snapshot = [dict(j) for j in raw_pool]
    user_snapshot = dict(user)
    user_snapshot.setdefault("bot_id", bot_id)

    u_mutes, u_follows = (set(), set())
    if uid:
        u_mutes, u_follows = await get_user_company_prefs(uid, is_pro=is_pro)

    return await asyncio.to_thread(
        _score_onboarding_preview_candidates,
        user_snapshot,
        pool_snapshot,
        set(u_mutes),
        set(u_follows),
        now_utc,
    )
