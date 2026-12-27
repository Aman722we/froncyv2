"""RFC-018 golden test suite for unified job filtering, role purity, and geo eligibility."""
import json
import subprocess
import sys
import time
from pathlib import Path

import pytest

from config import settings
from services.career_sync import should_suppress_push_alert
from utils.constants import compute_role_alignment, get_missing_title_tech, resolve_user_stream
from utils.job_filter import (
    DECISION_ALLOW,
    DECISION_DROP,
    DECISION_REVIEW,
    evaluate_geo_eligibility,
    evaluate_job_ingestion,
    evaluate_role_purity,
    get_rule_version,
    is_allowed_on_surface,
)

FIXTURE_PATH = Path(__file__).resolve().parent / "fixtures" / "golden_jobs_rfc018.json"


def _load_fixtures() -> list[dict]:
    return json.loads(FIXTURE_PATH.read_text(encoding="utf-8"))


def test_pure_python_import_no_db_or_telegram():
    """utils.job_filter must NOT import db, telegram, asyncpg, httpx, or config."""
    code = (
        "import sys; import utils.job_filter; "
        "bad = [m for m in sys.modules if m.startswith(('db', 'telegram', 'asyncpg', 'httpx', 'config'))]; "
        "assert not bad, f'Forbidden imports: {bad}'"
    )
    proc = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=False)
    assert proc.returncode == 0, f"Pure import failed: {proc.stderr or proc.stdout}"


@pytest.mark.parametrize("row", _load_fixtures(), ids=lambda r: f"#{r['id']}_{r['expected']}")
def test_golden_audit_fixtures(row):
    res = evaluate_job_ingestion(row["title"], row.get("dept", ""), row["location"])
    assert res.decision == row["expected"], (
        f"Job #{row['id']} '{row['title']}' ({row['location']}): "
        f"expected {row['expected']}({row['reason']}), got {res.decision}({res.reason})"
    )
    assert res.reason == row["reason"], (
        f"Job #{row['id']} '{row['title']}': expected reason {row['reason']}, got {res.reason}"
    )
    assert res.rule_version == get_rule_version()


def test_golden_set_timing_measurement():
    fixtures = _load_fixtures()
    t0 = time.perf_counter()
    for _ in range(10):
        for row in fixtures:
            evaluate_job_ingestion(row["title"], row.get("dept", ""), row["location"])
    elapsed_ms = (time.perf_counter() - t0) * 1000.0
    per_job_ms = elapsed_ms / (10 * len(fixtures))
    assert per_job_ms >= 0.0
    print(f"\n[RFC-018 Benchmark] {len(fixtures)} fixtures x10 = {elapsed_ms:.2f}ms ({per_job_ms:.4f}ms/job)")


@pytest.mark.parametrize(
    "loc,expected_bucket,expected_allowed",
    [
        ("Remote U.S.", "foreign", False),
        ("Remote, U.S.", "foreign", False),
        ("Remote - U.K.", "foreign", False),
        ("Remote - India / US", "india_tech", True),
        ("Remote (EMEA)", "foreign", False),
        (" -REMOTE, BULGARIA-", "foreign", False),
        ("Bengaluru, IN", "india_tech", True),
        ("Indianapolis, IN", "foreign", False),
        ("New Mexico", "foreign", False),
        ("Georgia", "unclassified", False),
        ("Georgia - Atlanta", "foreign", False),
        ("Remote - CA", "foreign", False),
        ("Home Based - Americas; Home Based - APAC; Home based - EMEA", "apac_eligible", True),
        ("3 Locations", "unclassified_pending", True),
        ("Remote Finland", "foreign", False),
        ("Remote Belgium", "foreign", False),
        ("Remote - European Union", "foreign", False),
        ("The Philippines (Remote)", "foreign", False),
        ("Remote - Costa Rica", "foreign", False),
        ("Denmark - Remote", "foreign", False),
        ("NY, SF or Remote", "foreign", False),
        ("Remote - SF Bay Area", "foreign", False),
        ("Remote - DC", "foreign", False),
        ("Remote - NYC", "foreign", False),
        ("Remote", "remote_ambiguous", True),
        ("Remote, Global", "remote_global", True),
    ],
)
def test_geo_edge_cases(loc, expected_bucket, expected_allowed):
    res = evaluate_geo_eligibility("Software Engineer", loc)
    assert res.bucket == expected_bucket, f"loc={loc!r}: expected {expected_bucket}, got {res.bucket} ({res.reason})"
    assert res.allowed_for_india == expected_allowed


def test_citizenship_lock_overrides_location():
    res = evaluate_geo_eligibility("Software Engineer (U.S. Citizen)", "Remote, Global")
    assert res.bucket == "foreign"
    assert res.allowed_for_india is False
    assert res.reason == "geo_citizenship_lock"


def test_precedence_strong_head_beats_dept_veto():
    res = evaluate_role_purity("Software Engineer", department="Sales")
    assert res.decision == DECISION_ALLOW
    assert res.reason == "strong_software_head"


def test_precedence_hard_non_tech_head_beats_weak_tech_word():
    res = evaluate_role_purity("AI Trainer - Software Engineering", department="AI")
    assert res.decision == DECISION_DROP
    assert res.reason == "hard_non_tech_head"


def test_surface_matrix_review_bucket():
    title = "Forward Deployed Engineer (FDE) - L3"
    loc = "Chennai, TN, India"
    assert is_allowed_on_surface("browse", title, loc).decision == DECISION_REVIEW
    assert is_allowed_on_surface("digest", title, loc).decision == DECISION_DROP
    assert is_allowed_on_surface("instant", title, loc).decision == DECISION_DROP
    assert is_allowed_on_surface("sample", title, loc).decision == DECISION_DROP
    assert is_allowed_on_surface("live_jobs", title, loc).decision == DECISION_DROP


def test_surface_matrix_remote_ambiguous_dynamic_verified_india():
    assert is_allowed_on_surface(
        "instant", "Backend Engineer", "Remote", company_id=999, india_verified_company_ids=set()
    ).decision == DECISION_DROP
    assert is_allowed_on_surface(
        "instant", "Backend Engineer", "Remote", company_id=101, india_verified_company_ids={101}
    ).decision == DECISION_ALLOW
    assert is_allowed_on_surface(
        "browse", "Backend Engineer", "Remote", company_id=999, india_verified_company_ids=set()
    ).decision == DECISION_ALLOW
    assert is_allowed_on_surface(
        "digest", "Backend Engineer", "Remote", company_id=999, india_verified_company_ids=set()
    ).decision == DECISION_ALLOW
    assert is_allowed_on_surface(
        "live_jobs", "Backend Engineer", "Remote", company_id=101, india_verified_company_ids={101}
    ).decision == DECISION_DROP


def test_surface_matrix_aggregator_followed_vs_unfollowed():
    title = "Senior Backend Engineer"
    loc = "Bengaluru, India"
    # Unfollowed aggregator blocked on instant, sample, live_jobs
    assert is_allowed_on_surface("instant", title, loc, company_id=77, is_aggregator=True).decision == DECISION_DROP
    assert is_allowed_on_surface("sample", title, loc, company_id=77, is_aggregator=True).decision == DECISION_DROP
    assert is_allowed_on_surface("live_jobs", title, loc, company_id=77, is_aggregator=True).decision == DECISION_DROP
    # Followed aggregator passes!
    assert is_allowed_on_surface(
        "instant", title, loc, company_id=77, is_aggregator=True, user_follows={77}
    ).decision == DECISION_ALLOW


def test_power_platform_stack_lock_nielseniq_9802(monkeypatch):
    monkeypatch.setattr(settings, "UNIFIED_JOB_FILTER", True)
    job = {
        "id": 9802,
        "title": "Senior Software Engineer (Power Platform, Microsoft Dynamics 365, PL-600)",
        "location": "Pune, MH, India",
        "company_id": 55,
        "min_yoe": 5,
        "is_aggregator": False,
    }
    pp_user = {"role_pref": "backend", "skills": ["Power Platform", "Dynamics 365"], "experience_level": "5"}
    fe_user = {"role_pref": "frontend", "skills": ["React", "TypeScript", "Next.js"], "experience_level": "5"}

    assert get_missing_title_tech(pp_user["skills"], job["title"]) == []
    assert get_missing_title_tech(fe_user["skills"], job["title"]) != []

    pp_match = {"skill_pct": 90, "missing_title_tech": get_missing_title_tech(pp_user["skills"], job["title"])}
    fe_match = {"skill_pct": 50, "missing_title_tech": get_missing_title_tech(fe_user["skills"], job["title"])}

    assert should_suppress_push_alert(pp_user, job, pp_match, set()) is None
    assert should_suppress_push_alert(fe_user, job, fe_match, set()) is not None


def test_user_stream_other_no_longer_bypasses_non_tech_veto(monkeypatch):
    monkeypatch.setattr(settings, "UNIFIED_JOB_FILTER", True)
    other_info = resolve_user_stream("salesforce developer", ["Salesforce", "Apex"])
    assert compute_role_alignment(other_info, {"title": "Operations Engineer"}) == 0
    assert compute_role_alignment(other_info, {"title": "Business Analyst"}) == 0
    # Legitimate Salesforce Developer stays aligned!
    assert compute_role_alignment(other_info, {"title": "Salesforce Developer"}) >= 70
