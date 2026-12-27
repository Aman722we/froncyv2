"""
Google Sheets Shared Brain Sync (B-009).
- Live event hook: log /start, onboarding completion, and Pro payment events to Bot_Activity.
- 24-hour scheduled sync: refresh Live_Jobs (200 freshest India-eligible roles) & Live DB stats in Founder_Memory.
Fails softly whenever GOOGLE_SERVICE_ACCOUNT_JSON or COMMAND_SHEET_ID is not configured.
"""
from __future__ import annotations

import asyncio
from collections import Counter
from datetime import datetime, timezone
import json
import re
from typing import Any
from urllib.parse import quote
from zoneinfo import ZoneInfo

import httpx
from loguru import logger

from config import settings
from utils.geo_classifier import matches_user_location_pref

_SHEETS_SCOPE = "https://www.googleapis.com/auth/spreadsheets"
_SHEETS_API_BASE = "https://sheets.googleapis.com/v4/spreadsheets"
_IST = ZoneInfo("Asia/Kolkata")

_FOREIGN_REMOTE_RE = re.compile(
    r"\b(bulgaria|poland|romania|ukraine|brazil|mexico|canada|germany|france|spain|uk|united kingdom|united states|usa|ireland|netherlands|singapore|australia)\b",
    re.IGNORECASE,
)

_cached_creds = None


def is_sheets_sync_configured() -> bool:
    """Return True if both service account JSON and target sheet ID are configured."""
    return bool((settings.GOOGLE_SERVICE_ACCOUNT_JSON or "").strip() and (settings.COMMAND_SHEET_ID or "").strip())


def _classify_live_stream(title: str) -> str:
    t = (title or "").lower()
    if re.search(r"\b(salesforce|sfdc|apex|lwc)\b", t):
        return "Salesforce"
    if re.search(r"\b(front.?end|react|angular|vue|ui engineer|ui developer)\b", t):
        return "Frontend"
    if re.search(r"\b(back.?end|golang|django|fastapi|spring|node\.?js|java developer|python developer|api engineer)\b", t):
        return "Backend"
    if re.search(r"\b(full.?stack)\b", t):
        return "Fullstack"
    if re.search(r"\b(data|ml|machine learning|ai|artificial intelligence|llm|nlp|analytics|scientist|genai)\b", t):
        return "Data / AI / ML"
    if re.search(r"\b(software|sde|member of technical staff|mts|developer|programmer)\b", t) and not re.search(
        r"\b(devops|sre|reliability|security|secops|qa|test|quality|network|mechanical|ecu|hardware|sales|support|recruiter|product manager|designer)\b",
        t,
    ):
        return "SDE / Software"
    return "Other Tech"


def _parse_service_account_json(sa_json_str: str) -> dict:
    """Parse Service Account JSON robustly across single-line and multiline Railway ENV formats."""
    raw = (sa_json_str or "").strip()
    if len(raw) >= 2 and raw[0] == raw[-1] and raw[0] in ('"', "'"):
        raw = raw[1:-1].strip()
    try:
        info = json.loads(raw, strict=False)
    except json.JSONDecodeError:
        unescaped = raw.replace('\\"', '"')
        info = json.loads(unescaped, strict=False)
    if isinstance(info, str):
        info = json.loads(info, strict=False)
    pk = info.get("private_key")
    if isinstance(pk, str):
        pk = pk.replace("\\n", "\n")
        # Strip accidental blank lines/spaces around PEM line wraps
        pk = "\n".join(line.strip() for line in pk.splitlines() if line.strip()) + "\n"
        info["private_key"] = pk
    return info


def _refresh_token_sync(sa_json_str: str) -> str:
    """Mint/refresh Google OAuth2 access token from Service Account JSON."""
    global _cached_creds
    from google.auth.transport.requests import Request
    from google.oauth2 import service_account

    if _cached_creds is None:
        info = _parse_service_account_json(sa_json_str)
        _cached_creds = service_account.Credentials.from_service_account_info(
            info, scopes=[_SHEETS_SCOPE]
        )
    if not _cached_creds.valid or not _cached_creds.token:
        _cached_creds.refresh(Request())
    return str(_cached_creds.token)


async def _get_access_token() -> str | None:
    sa_raw = (settings.GOOGLE_SERVICE_ACCOUNT_JSON or "").strip()
    if not sa_raw or not (settings.COMMAND_SHEET_ID or "").strip():
        return None
    return await asyncio.to_thread(_refresh_token_sync, sa_raw)


def _encode_range(range_name: str) -> str:
    return quote(range_name, safe="!:")


async def log_bot_activity_to_sheet(
    *,
    event: str,
    telegram_id: int | str,
    first_name: str | None = None,
    username: str | None = None,
    invite_code: str | None = None,
    stream: str | None = None,
    yoe: Any = None,
    plan: str | None = None,
    details: str | None = None,
) -> bool:
    """
    Append one activity row to Bot_Activity!A:J in COMMAND_SHEET_ID.
    Safe non-raising helper: returns False if unconfigured or on error.
    """
    if not is_sheets_sync_configured():
        logger.debug("[SheetsSync] Skipping Bot_Activity log (COMMAND_SHEET_ID or GOOGLE_SERVICE_ACCOUNT_JSON missing).")
        return False

    try:
        token = await _get_access_token()
        if not token:
            return False

        sheet_id = settings.COMMAND_SHEET_ID.strip()
        ts_ist = datetime.now(_IST).strftime("%Y-%m-%d %H:%M IST")
        username_str = f"@{username}" if username else "(no username)"
        row = [
            ts_ist,
            str(event or "").strip(),
            str(invite_code or "").strip(),
            str(first_name or "Unknown").strip(),
            username_str,
            str(telegram_id),
            str(stream or "").strip(),
            "" if yoe is None else str(yoe).strip(),
            str(plan or "free").strip(),
            str(details or "").strip(),
        ]
        url = (
            f"{_SHEETS_API_BASE}/{sheet_id}/values/"
            f"{_encode_range('Bot_Activity!A:J')}:append"
            f"?valueInputOption=USER_ENTERED&insertDataOption=INSERT_ROWS"
        )
        headers = {"Authorization": f"Bearer {token}", "Content-Type": "application/json"}
        async with httpx.AsyncClient(timeout=10.0) as client:
            resp = await client.post(url, headers=headers, json={"values": [row]})
            if resp.status_code >= 400:
                logger.warning(f"[SheetsSync] Bot_Activity append failed ({resp.status_code}): {resp.text[:200]}")
                return False
        logger.info(f"[SheetsSync] Logged Bot_Activity event={event} user={telegram_id} code={invite_code or '-'}")
        return True
    except Exception as e:
        logger.warning(f"[SheetsSync] Failed to log Bot_Activity (non-critical): {e}")
        return False


def build_live_jobs_and_stats(
    rows: list[dict],
    total_active: int,
    wt_map: dict[str, int],
    now_ist: datetime | None = None,
) -> tuple[list[list[Any]], str, str]:
    """
    Build top-200 Live_Jobs sheet values (all active Salesforce <= 6 YOE + freshest 2-5 YOE SDE/Backend/Fullstack)
    plus updated summary texts for Founder_Memory.
    """
    india_jobs: list[dict] = []
    use_unified = False
    try:
        from config import settings
        use_unified = bool(settings.UNIFIED_JOB_FILTER)
    except Exception:
        use_unified = False
    for r in rows:
        d = dict(r)
        if use_unified:
            from utils.job_filter import DECISION_ALLOW, is_allowed_on_surface
            if is_allowed_on_surface(
                "live_jobs",
                d.get("title") or "",
                d.get("location") or "",
                company_id=d.get("company_id"),
                is_aggregator=bool(d.get("is_aggregator") is True),
            ).decision != DECISION_ALLOW:
                continue
        else:
            if not matches_user_location_pref("all", d):
                continue
            loc_raw_chk = (d.get("location") or "").strip()
            if _FOREIGN_REMOTE_RE.search(loc_raw_chk) and "india" not in loc_raw_chk.lower():
                continue
        loc_raw = (d.get("location") or "").strip()
        stream = _classify_live_stream(d.get("title") or "")
        yoe = int(d.get("min_yoe") or 0)
        ts = d.get("posted_at") or d.get("first_seen_at")
        dt_str = ts.strftime("%Y-%m-%d") if ts else ""
        india_jobs.append(
            {
                "ts": ts.timestamp() if ts else 0.0,
                "company": (d.get("company") or "").strip(),
                "title": (d.get("title") or "").strip(),
                "stream": stream,
                "yoe": yoe,
                "workplace": (d.get("workplace_type") or "").strip(),
                "location": loc_raw[:60],
                "posted": dt_str,
                "url": (d.get("url") or "").strip(),
            }
        )

    sf_jobs = sorted(
        [j for j in india_jobs if j["stream"] == "Salesforce" and j["yoe"] <= 6],
        key=lambda x: -x["ts"],
    )
    core_2_5 = sorted(
        [j for j in india_jobs if j["stream"] in ("SDE / Software", "Backend", "Fullstack") and 2 <= j["yoe"] <= 5],
        key=lambda x: -x["ts"],
    )
    seen_urls = {j["url"] for j in sf_jobs}
    remaining = max(0, 200 - len(sf_jobs))
    combined = sf_jobs + [j for j in core_2_5 if j["url"] not in seen_urls][:remaining]
    if len(combined) < 200:
        used = {j["url"] for j in combined}
        extras = sorted(
            [j for j in india_jobs if j["url"] not in used and 2 <= j["yoe"] <= 5],
            key=lambda x: -x["ts"],
        )
        combined.extend(extras[: 200 - len(combined)])

    top_200 = sorted(combined[:200], key=lambda x: -x["ts"])

    values: list[list[Any]] = [
        ["Company", "Title", "Stream", "Min YOE", "Workplace", "Location", "Posted", "Direct URL"]
    ]
    for j in top_200:
        values.append([
            j["company"],
            j["title"],
            j["stream"],
            j["yoe"],
            j["workplace"],
            j["location"],
            j["posted"],
            j["url"],
        ])

    sc = dict(Counter(j["stream"] for j in top_200))
    yc = dict(
        Counter(
            "2-5 YOE" if 2 <= j["yoe"] <= 5 else ("0-1 YOE" if j["yoe"] <= 1 else "5+ YOE")
            for j in top_200
        )
    )
    remote_cnt = wt_map.get("Remote", 0)
    onsite_cnt = wt_map.get("On-site", 0)
    hybrid_cnt = wt_map.get("Hybrid", 0)
    remote_pct = round(remote_cnt * 100 / max(1, total_active))
    stamp = (now_ist or datetime.now(_IST)).strftime("%Y-%m-%d %H:%M IST")

    totals_text = (
        f"{total_active} active jobs total (synced {stamp}): On-site={onsite_cnt}, "
        f"Remote={remote_cnt} ({remote_pct}%), Hybrid={hybrid_cnt}. "
        f"Never say 'most jobs are remote' — say 'over {remote_cnt} active Remote roles'."
    )
    tab_text = (
        f"Contains {len(top_200)} freshest India-eligible roles: all {len(sf_jobs)} active Salesforce (<=6 YOE) "
        f"+ freshest 2-5 YOE SDE/Backend/Fullstack. Streams: {sc}. YOE: {yc}. "
        "Always pull real company names & direct URLs from Live_Jobs."
    )
    return values, totals_text, tab_text


async def sync_command_sheet_24h() -> bool:
    """
    24-hour scheduled sync: refresh Live_Jobs (up to 200 roles) and update Live DB summary rows in Founder_Memory.
    Returns True on success, False if unconfigured or failed.
    """
    if not is_sheets_sync_configured():
        logger.debug("[SheetsSync] Skipping Bot_Activity log (COMMAND_SHEET_ID or GOOGLE_SERVICE_ACCOUNT_JSON missing).")
        return False

    try:
        from db.connection import get_pool
        pool = get_pool()
        async with pool.acquire() as conn:
            wt_rows = await conn.fetch(
                "SELECT COALESCE(workplace_type, 'Unknown') AS wt, COUNT(*) AS cnt "
                "FROM manual_jobs WHERE is_active = TRUE GROUP BY 1"
            )
            total_active = sum(int(r["cnt"]) for r in wt_rows)
            wt_map = {str(r["wt"]): int(r["cnt"]) for r in wt_rows}

            rows = await conn.fetch(
                """
                SELECT company, title, min_yoe, workplace_type, location, url, posted_at, first_seen_at
                FROM manual_jobs
                WHERE is_active = TRUE
                ORDER BY COALESCE(posted_at, first_seen_at) DESC
                LIMIT 2500
                """
            )

        values, totals_text, tab_text = build_live_jobs_and_stats([dict(r) for r in rows], total_active, wt_map)

        token = await _get_access_token()
        if not token:
            return False

        sheet_id = settings.COMMAND_SHEET_ID.strip()
        headers = {"Authorization": f"Bearer {token}", "Content-Type": "application/json"}

        async with httpx.AsyncClient(timeout=20.0) as client:
            # Clear existing Live_Jobs range first so fewer-than-200 days never leave stale rows below
            clear_url = f"{_SHEETS_API_BASE}/{sheet_id}/values/{_encode_range('Live_Jobs!A1:H500')}:clear"
            await client.post(clear_url, headers=headers, json={})

            write_url = (
                f"{_SHEETS_API_BASE}/{sheet_id}/values/{_encode_range(f'Live_Jobs!A1:H{len(values)}')}"
                "?valueInputOption=USER_ENTERED"
            )
            resp = await client.put(write_url, headers=headers, json={"values": values})
            if resp.status_code >= 400:
                logger.warning(f"[SheetsSync] Live_Jobs update failed ({resp.status_code}): {resp.text[:200]}")
                return False

            # Update Live DB Totals & Live_Jobs Tab rows inside Founder_Memory if present
            mem_read_url = f"{_SHEETS_API_BASE}/{sheet_id}/values/{_encode_range('Founder_Memory!A1:B30')}"
            mem_resp = await client.get(mem_read_url, headers=headers)
            if mem_resp.status_code < 400:
                existing = (mem_resp.json() or {}).get("values") or []
                for idx, row in enumerate(existing, start=1):
                    key = (row[0] if row else "").strip()
                    if key == "Live DB Totals":
                        u_url = (
                            f"{_SHEETS_API_BASE}/{sheet_id}/values/{_encode_range(f'Founder_Memory!B{idx}')}"
                            "?valueInputOption=USER_ENTERED"
                        )
                        await client.put(u_url, headers=headers, json={"values": [[totals_text]]})
                    elif key == "Live_Jobs Tab":
                        u_url = (
                            f"{_SHEETS_API_BASE}/{sheet_id}/values/{_encode_range(f'Founder_Memory!B{idx}')}"
                            "?valueInputOption=USER_ENTERED"
                        )
                        await client.put(u_url, headers=headers, json={"values": [[tab_text]]})

        logger.info(f"[SheetsSync] 24h Live_Jobs sync complete ({len(values) - 1} jobs, total_active={total_active})")
        return True
    except Exception as e:
        logger.warning(f"[SheetsSync] 24h sync failed (non-critical): {e}")
        return False
