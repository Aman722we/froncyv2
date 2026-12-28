"""
Unified Job Filtering, Role Purity & Geo-Eligibility Engine (RFC-018).

Pure-Python module: MUST NOT import db, telegram, config, or httpx.
Single authoritative rule source reading utils/role_rules.json (v2.0.0)
and returning structured decisions with reason codes and rule version.

Precedence:
  1. Hard Geo / Citizenship Lock veto -> DROP
  2. Role-head split (comma, ' - ', ' – ', ' — ', ' | ', '(')
  3. Strong Software Head -> ALLOW (beats suffix words & department vetoes)
  4. Hard Non-Tech Head / Compound Non-SW Engineer -> DROP
  5. Ambiguous / Review heads & borderline titles -> REVIEW
  6. Weak department veto -> DROP only if head is NOT a strong software head
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

DECISION_ALLOW = "ALLOW"
DECISION_REVIEW = "REVIEW"
DECISION_DROP = "DROP"

# High-confidence DROP reasons where ingestion skips LLM extraction immediately
HIGH_CONFIDENCE_DROP_REASONS = frozenset({
    "geo_foreign",
    "geo_citizenship_lock",
    "hard_non_tech_head",
    "non_sw_compound_engineer",
    "empty_title",
})

_RULES_PATH = Path(__file__).resolve().parent / "role_rules.json"


@dataclass(frozen=True)
class FilterResult:
    decision: str          # 'ALLOW' | 'REVIEW' | 'DROP'
    reason: str            # structured audit code
    rule_version: str      # version from role_rules.json
    role_head: str = ""    # extracted role head for telemetry


@dataclass(frozen=True)
class GeoResult:
    bucket: str            # india_tech | india_non_tech | apac_eligible | remote_global | remote_ambiguous | foreign | unclassified_pending | unclassified
    allowed_for_india: bool
    confidence: str        # high | low
    reason: str
    rule_version: str


def _compile_terms(terms: list[str], ignore_case: bool = True) -> re.Pattern:
    escaped = [re.escape(t.strip()) for t in terms if t and t.strip()]
    if not escaped:
        return re.compile(r"$^")
    # Longest first so multi-word phrases match before substrings
    escaped.sort(key=len, reverse=True)
    flags = re.IGNORECASE if ignore_case else 0
    return re.compile(r"\b(?:" + "|".join(escaped) + r")\b", flags)


@lru_cache(maxsize=1)
def _load_compiled_rules() -> dict:
    with _RULES_PATH.open("r", encoding="utf-8") as f:
        data = json.load(f)

    version = str(data.get("version", "unknown")).strip()
    cfg = data.get("rfc018") or {}

    india_cities = cfg.get("india_cities") or []
    foreign_terms = cfg.get("foreign_terms") or []
    foreign_codes = cfg.get("foreign_codes") or []
    strong_heads = cfg.get("strong_software_heads") or []
    review_heads = cfg.get("review_heads") or []
    hard_non_tech = cfg.get("hard_non_tech_heads") or []
    non_sw_prefixes = cfg.get("non_sw_engineer_prefixes") or []
    non_tech_depts = cfg.get("non_tech_dept_vetoes") or []
    citizenship_pats = cfg.get("citizenship_lock_patterns") or []
    eng_word_blocklist = data.get("engineering_word_blocklist") or []

    # Build compound non-SW engineer regex (e.g. "operations engineer", "mechanical ... engineer")
    prefix_alt = "|".join(re.escape(p) for p in sorted(non_sw_prefixes, key=len, reverse=True))
    re_compound_non_sw_eng = re.compile(
        rf"\b(?:{prefix_alt})(?:\s+\w+){{0,2}}\s+engineer(?:ing)?\b",
        re.IGNORECASE,
    ) if prefix_alt else re.compile(r"$^")

    # Also catch generic non-SW engineering heads like "engineer / executive - procurement planner (mechanical)"
    re_non_sw_domain_anywhere = re.compile(
        r"\b(?:mechanical|civil|structural|hvac|procurement\s+planner|material\s+planner|logistics\s+material|biomedical|aerospace)\b",
        re.IGNORECASE,
    )

    # Strong role heads allowing optional leading seniority prefixes
    strong_alt = "|".join(re.escape(h) for h in sorted(strong_heads, key=len, reverse=True))
    re_strong_head = re.compile(
        rf"\b(?:{strong_alt})\b",
        re.IGNORECASE,
    ) if strong_alt else re.compile(r"$^")

    # Generic bare "engineer" / "developer" head (check suffix context separately)
    re_generic_eng_head = re.compile(
        r"^(?:(?:senior|sr\.?|staff|principal|lead|junior|jr\.?|associate|entry[- ]level|founding|head of|director of|vp of)\s+)*(?:engineer|developer|software|sde)\b",
        re.IGNORECASE,
    )
    re_tech_suffix_hint = re.compile(
        r"\b(?:tech|software|backend|back-end|frontend|front-end|fullstack|full-stack|cloud|platform|infra|infrastructure|data|ml|ai|api|distributed|systems|security|mobile|android|ios|web|gtm\s+tech|devops|sre|automation|qa|test|embedded|firmware)\b",
        re.IGNORECASE,
    )

    # Build Indian-city-preceded "IN" regex (e.g. "Bengaluru, IN" vs "Indianapolis, IN")
    in_city_alt = "|".join(re.escape(c) for c in sorted(india_cities, key=len, reverse=True) if c.lower() != "india")
    re_india_city_code = re.compile(
        rf"\b(?:{in_city_alt})\s*,\s*(?:[A-Za-z\s]+,\s*)?IN\b",
        re.IGNORECASE,
    ) if in_city_alt else re.compile(r"$^")

    return {
        "version": version,
        "re_india_cities": _compile_terms(india_cities, ignore_case=True),
        "re_india_token": re.compile(r"\bindia\b", re.IGNORECASE),
        "re_india_ind": re.compile(r"\bIND\b"),
        "re_india_code_in": re.compile(r"\bIN\b"),
        "re_india_city_code": re_india_city_code,
        "re_foreign_terms": _compile_terms(foreign_terms, ignore_case=True),
        "re_foreign_codes": _compile_terms(foreign_codes, ignore_case=False),
        "re_citizenship": _compile_terms(citizenship_pats, ignore_case=True),
        "re_global_remote": re.compile(
            r"\b(?:worldwide|global\s+remote|remote\s*[-–—:,]\s*global|work\s+from\s+anywhere|anywhere\s+in\s+the\s+world|remote\s*[-–—:,]\s*anywhere|anywhere)\b|\bglobal\b",
            re.IGNORECASE,
        ),
        "re_apac": re.compile(r"\b(?:apac|asia[- ]pacific)\b", re.IGNORECASE),
        "re_apac_ex_india": re.compile(r"\bapac\s*\(?\s*ex(?:cl(?:uding)?)?\.?\s*india", re.IGNORECASE),
        "re_ambiguous_remote": re.compile(
            r"\b(?:remote|wfh|telecommute|work\s*from\s*home|virtual|home\s*based)\b",
            re.IGNORECASE,
        ),
        "re_n_locations": re.compile(r"^\d+\s+locations?$", re.IGNORECASE),
        "re_georgia_disambig": re.compile(
            r"\b(?:tbilisi|atlanta|mclean|savannah|augusta|ga)\b",
            re.IGNORECASE,
        ),
        "re_strong_head": re_strong_head,
        "re_review_head": _compile_terms(review_heads, ignore_case=True),
        "re_hard_non_tech": _compile_terms(hard_non_tech, ignore_case=True),
        "re_compound_non_sw_eng": re_compound_non_sw_eng,
        "re_non_sw_domain_anywhere": re_non_sw_domain_anywhere,
        "re_non_tech_dept": _compile_terms(non_tech_depts, ignore_case=True),
        "re_generic_eng_head": re_generic_eng_head,
        "re_tech_suffix_hint": re_tech_suffix_hint,
        "re_devops_sre_override": re.compile(r"\b(?:devops|sre|site\s+reliability|mlops|devsecops|platform|machine\s+learning\s+operations|ml\s+operations)\b", re.IGNORECASE),
        "re_weak_tech": re.compile(r"\b(?:data|ai|ml|tech|technical|developer|engineer|software|cyber|cloud|security|analytics)\b", re.IGNORECASE),
        "re_eng_word_blocklist": _compile_terms(eng_word_blocklist, ignore_case=True),
    }


def get_rule_version() -> str:
    return _load_compiled_rules()["version"]


def normalize_location_text(raw: str | None) -> str:
    """
    Normalize punctuation/dashes and strip dots inside dotted abbreviations
    (e.g. 'U.S.A.' -> 'USA', 'U.S.' -> 'US', 'U.K.' -> 'UK', 'D.C.' -> 'DC')
    so regex word boundaries work reliably before spaces or end-of-string.
    """
    if not raw:
        return ""
    s = str(raw).strip()
    # Replace unicode dashes with ASCII hyphen
    s = re.sub(r"[–—]", "-", s)
    # Strip leading/trailing dashes/spaces like " -REMOTE, BULGARIA- "
    s = s.strip(" -,:;|/")
    # Collapse repeated whitespace
    s = re.sub(r"\s+", " ", s)
    # Normalize dotted initialisms: "U.S.A." -> "USA", "U.S." -> "US", "U.K." -> "UK", "D.C." -> "DC"
    # Repeat-safe: matches 2+ single-letter-dot groups like U.S. or U.S.A.
    def _collapse_dotted(m: re.Match) -> str:
        return m.group(0).replace(".", "")

    s = re.sub(r"\b(?:[A-Za-z]\.){2,}", _collapse_dotted, s)
    return s.strip()


def split_role_head(title: str | None) -> tuple[str, str]:
    """
    Split title into (role_head, team_suffix) at the first separator:
    comma, spaced hyphen/en-dash/em-dash, pipe, or opening parenthesis.
    """
    raw = re.sub(r"\s+", " ", (title or "").strip())
    if not raw:
        return "", ""
    # Replace underscores used as word separators (e.g. "Software Engineer_Full_Stack")
    raw_clean = re.sub(r"(?<=[A-Za-z0-9])_(?=[A-Za-z0-9])", " ", raw)
    parts = re.split(r"(?:\s*,\s*|\s+[-–—|]\s+|\s*\(\s*)", raw_clean, maxsplit=1)
    head = parts[0].strip()
    suffix = parts[1].rstrip(")").strip() if len(parts) > 1 else ""
    return head, suffix


def _split_locations(raw_locations: list[str] | str | None) -> list[str]:
    if raw_locations is None:
        return []
    items = [raw_locations] if isinstance(raw_locations, str) else [str(x) for x in raw_locations if x]
    parts: list[str] = []
    for item in items:
        for seg in re.split(r"(?:;|\||\n|\s+/\s+)", str(item)):
            norm = normalize_location_text(seg)
            if norm:
                parts.append(norm)
    return parts


def _classify_single_location_part(part: str, rules: dict) -> str:
    """
    Classify ONE normalized location segment into:
      'india' | 'foreign' | 'apac_eligible' | 'remote_global' | 'remote_ambiguous' | 'unclassified_pending' | 'unclassified'
    """
    if not part:
        return "unclassified"

    if rules["re_n_locations"].match(part):
        return "unclassified_pending"

    # Mask "New Mexico" so it does not match "Mexico" independently (still caught as foreign US state!)
    masked = re.sub(r"\bnew\s+mexico\b", "NEW_MEXICO_US_STATE", part, flags=re.IGNORECASE)

    # Check India explicitly first (exact token 'India', NOT 'Indiana', and safe city-preceded 'IN')
    has_india_word = bool(rules["re_india_token"].search(part))
    has_india_city = bool(rules["re_india_cities"].search(part))
    has_ind_code = bool(rules["re_india_ind"].search(part))
    has_india_in_code = bool(rules["re_india_city_code"].search(part))

    if has_india_word or has_india_city or has_ind_code or has_india_in_code:
        return "india"

    # Special handling for bare "Georgia" (ambiguous between US state & country)
    if re.search(r"\bgeorgia\b", part, re.IGNORECASE):
        if rules["re_georgia_disambig"].search(part):
            return "foreign"
        # Pure "Georgia" with no city/code stays ambiguous/unclassified (not auto-India, not auto-US)
        if re.fullmatch(r"(?:remote\s*[-,: ]*)?georgia", part.strip(), re.IGNORECASE):
            return "unclassified"
        return "foreign"

    # Explicit foreign check (case-insensitive terms + uppercase 2-letter codes)
    if (
        "NEW_MEXICO_US_STATE" in masked
        or rules["re_foreign_terms"].search(masked)
        or rules["re_foreign_codes"].search(masked)
    ):
        return "foreign"

    # Check standalone "IN" ONLY if preceded by non-foreign context (e.g. "IN, KA, Bengaluru" already caught above!)
    # If standalone "IN" appears WITHOUT an Indian city and WITHOUT "India", treat as ambiguous/foreign (Indiana risk)
    if rules["re_india_code_in"].search(part) and not (has_india_word or has_india_city):
        return "foreign"

    # Explicit APAC (low confidence; does NOT override foreign parts in the same segment)
    if rules["re_apac"].search(part):
        if rules["re_apac_ex_india"].search(part):
            return "foreign"
        return "apac_eligible"

    # Explicit global/worldwide remote
    if rules["re_global_remote"].search(part):
        return "remote_global"

    # Generic ambiguous remote ("Remote", "WFH", "Home based")
    if rules["re_ambiguous_remote"].search(part):
        return "remote_ambiguous"

    return "unclassified"


def evaluate_geo_eligibility(
    title: str | None,
    location_raw: str | None,
    locations_list: list[str] | None = None,
) -> GeoResult:
    """
    Evaluate location + citizenship locks across single or multi-location strings.
    Per-part classification ensures 'Remote - India / US' stays India,
    while 'Remote (EMEA)', 'Remote U.S.', and ' -REMOTE, BULGARIA-' are dropped.
    """
    rules = _load_compiled_rules()
    ver = rules["version"]

    # 1. Citizenship / clearance lock check (title or location)
    norm_title = normalize_location_text(title)
    norm_loc = normalize_location_text(location_raw)
    if rules["re_citizenship"].search(norm_title) or rules["re_citizenship"].search(norm_loc):
        return GeoResult(
            bucket="foreign",
            allowed_for_india=False,
            confidence="high",
            reason="geo_citizenship_lock",
            rule_version=ver,
        )

    parts = _split_locations(locations_list if locations_list is not None else location_raw)
    if not parts:
        return GeoResult(
            bucket="unclassified",
            allowed_for_india=False,
            confidence="low",
            reason="geo_empty",
            rule_version=ver,
        )

    part_buckets = [_classify_single_location_part(p, rules) for p in parts]

    # Priority across parts:
    # 1) ANY explicit India part -> eligible India (handles "Remote - India / US" and multi-office postings)
    if "india" in part_buckets:
        return GeoResult(
            bucket="india_tech",
            allowed_for_india=True,
            confidence="high",
            reason="geo_india",
            rule_version=ver,
        )

    # 2) ANY APAC part (without ex-India) -> low-confidence APAC eligible
    #    (handles "Home Based - Americas; Home Based - APAC; Home based - EMEA")
    if "apac_eligible" in part_buckets:
        return GeoResult(
            bucket="apac_eligible",
            allowed_for_india=True,
            confidence="low",
            reason="geo_apac_eligible",
            rule_version=ver,
        )

    # 3) Explicit global/worldwide remote
    if "remote_global" in part_buckets:
        return GeoResult(
            bucket="remote_global",
            allowed_for_india=True,
            confidence="high",
            reason="geo_remote_global",
            rule_version=ver,
        )

    # 4) Workday "N Locations" pending detail check
    if "unclassified_pending" in part_buckets:
        return GeoResult(
            bucket="unclassified_pending",
            allowed_for_india=True,
            confidence="low",
            reason="geo_pending_multi_location",
            rule_version=ver,
        )

    # 5) All or any explicitly foreign with NO India/APAC/global override -> DROP
    if "foreign" in part_buckets:
        return GeoResult(
            bucket="foreign",
            allowed_for_india=False,
            confidence="high",
            reason="geo_foreign",
            rule_version=ver,
        )

    # 6) Generic ambiguous remote ("Remote", "WFH")
    if "remote_ambiguous" in part_buckets:
        # When location is vague/remote-only (no country specified), check title for explicit foreign city/state
        if rules["re_foreign_terms"].search(norm_title):
            return GeoResult(
                bucket="foreign",
                allowed_for_india=False,
                confidence="high",
                reason="geo_foreign_in_title",
                rule_version=ver,
            )
        return GeoResult(
            bucket="remote_ambiguous",
            allowed_for_india=True,
            confidence="low",
            reason="geo_remote_ambiguous",
            rule_version=ver,
        )

    # 7) Vague non-country locations like "Hybrid", "Distributed", "Multiple" -> check title for foreign cities/states
    if rules["re_foreign_terms"].search(norm_title):
        return GeoResult(
            bucket="foreign",
            allowed_for_india=False,
            confidence="high",
            reason="geo_foreign_in_title",
            rule_version=ver,
        )

    return GeoResult(
        bucket="unclassified",
        allowed_for_india=False,
        confidence="low",
        reason="geo_unclassified",
        rule_version=ver,
    )


def evaluate_role_purity(title: str | None, department: str = "") -> FilterResult:
    """
    RFC-018 Role-Head Precedence Model (title-first; dept is weak veto only):
      1. Empty title -> DROP
      2. Non-SW compound engineer ("operations engineer" unless devops/sre,
         "mechanical/civil/logistics/procurement ... engineer") -> DROP
      3. Strong software head -> ALLOW (beats suffix words & department vetoes!)
      4. Hard non-tech head -> DROP
      5. Review heads (Solutions/FDE/Customer/GTM Engineer, UI/UX/Product Designer,
         Technical Consultant, etc.) -> REVIEW
      6. Bare generic engineer/developer head -> ALLOW if tech suffix hint, else REVIEW
      7. Weak department veto -> DROP only if head did not match strong software head
      8. Fallback: weak tech word in head -> REVIEW, else DROP
    """
    rules = _load_compiled_rules()
    ver = rules["version"]

    raw_title = (title or "").strip()
    if not raw_title:
        return FilterResult(DECISION_DROP, "empty_title", ver, "")

    head, suffix = split_role_head(raw_title)
    dept_clean = (department or "").strip()
    # Full head before major delimiter (preserves internal commas like "Governance, Risk and Compliance Analyst")
    pre_delim_head = re.split(r"(?:\s+[-–—|]\s+|\s*\(\s*)", re.sub(r"\s+", " ", raw_title), maxsplit=1)[0].strip()

    # Step 0: Explicit full-title blocklist from role_rules.json (e.g. "system engineer, endpoint",
    # "production service engineer", "survey programmer", "developer relations")
    if rules["re_eng_word_blocklist"].search(raw_title):
        return FilterResult(DECISION_DROP, "non_sw_compound_engineer", ver, head)

    # Step 1: Non-software compound engineer check (catches "Operations Engineer",
    # "Logistics Material Planner - Sr. Engineer", "Procurement Planner (Mechanical)")
    if rules["re_strong_head"].search(head):
        # Strong software heads beat suffix words AND dept vetoes (e.g. "SDE II, Account Compliance Tech",
        # "Quantitative Developer, Risk Technology", "Senior Machine Learning Operations Engineer")
        # Unless it is explicitly a compound non-SW engineer like "Operations Engineer" without DevOps/SRE.
        if rules["re_compound_non_sw_eng"].search(head) and not rules["re_devops_sre_override"].search(raw_title):
            return FilterResult(DECISION_DROP, "non_sw_compound_engineer", ver, head)
        return FilterResult(DECISION_ALLOW, "strong_software_head", ver, head)

    if rules["re_compound_non_sw_eng"].search(head):
        if not rules["re_devops_sre_override"].search(raw_title):
            return FilterResult(DECISION_DROP, "non_sw_compound_engineer", ver, head)

    if rules["re_non_sw_domain_anywhere"].search(raw_title):
        return FilterResult(DECISION_DROP, "non_sw_compound_engineer", ver, head)

    # Step 3: Hard non-tech head veto (on role head, preserving commas inside phrases like
    # "Governance, Risk and Compliance Analyst", plus exact compound titles like "Executive - Reporting")
    if (
        rules["re_hard_non_tech"].search(head)
        or rules["re_hard_non_tech"].search(pre_delim_head)
        or re.search(r"\bexecutive\s*-\s*reporting\b", raw_title, re.IGNORECASE)
    ):
        return FilterResult(DECISION_DROP, "hard_non_tech_head", ver, head)

    # Step 4: Review heads (FDE, Solutions Engineer, GTM Engineer, Customer Engineer, etc.)
    if rules["re_review_head"].search(head):
        return FilterResult(DECISION_REVIEW, "review_adjacent_head", ver, head)

    # Step 5: Bare generic "Engineer" / "Developer" head (e.g. "Senior Engineer - GTM Tech")
    if rules["re_generic_eng_head"].search(head):
        # If suffix or title explicitly names a non-tech domain like "Procurement Planner" it was caught in Step 1.
        # If suffix names tech ("GTM Tech", "Backend", "Platform", "Cloud", etc.) -> ALLOW
        if suffix and rules["re_tech_suffix_hint"].search(suffix):
            return FilterResult(DECISION_ALLOW, "generic_eng_head_tech_suffix", ver, head)
        return FilterResult(DECISION_REVIEW, "generic_eng_head_ambiguous", ver, head)

    # Step 6: Weak department veto (ONLY reached if head wasn't a strong software head)
    if dept_clean and rules["re_non_tech_dept"].search(dept_clean):
        return FilterResult(DECISION_DROP, "weak_dept_non_tech", ver, head)

    # Step 7: Any remaining weak tech token in head -> REVIEW for audit instead of silent DROP
    if rules["re_weak_tech"].search(head):
        return FilterResult(DECISION_REVIEW, "weak_tech_head_review", ver, head)

    return FilterResult(DECISION_DROP, "non_tech_no_software_head", ver, head)


def evaluate_job_ingestion(
    title: str | None,
    department: str = "",
    location_raw: str | None = None,
    locations_list: list[str] | None = None,
) -> FilterResult:
    """
    Combined RFC-018 ingestion gate: Geo first, then Role Purity.
    Caller skips LLM when decision == 'DROP' and reason in HIGH_CONFIDENCE_DROP_REASONS.
    """
    ver = get_rule_version()
    head, _ = split_role_head(title)

    geo = evaluate_geo_eligibility(title, location_raw, locations_list)
    if not geo.allowed_for_india:
        return FilterResult(DECISION_DROP, geo.reason, ver, head)

    role = evaluate_role_purity(title, department)
    if role.decision == DECISION_DROP:
        return role

    if geo.bucket in ("unclassified_pending", "apac_eligible"):
        # Keep stored for audit/detail check, flag as REVIEW so instant alerts stay clean
        if role.decision == DECISION_ALLOW:
            return FilterResult(DECISION_REVIEW, geo.reason, ver, head)

    return role


def is_allowed_on_surface(
    surface: str,
    title: str | None,
    location_raw: str | None,
    *,
    company_id: int | None = None,
    is_aggregator: bool = False,
    user_follows: set[int] | None = None,
    india_verified_company_ids: set[int] | None = None,
    department: str = "",
) -> FilterResult:
    """
    Single authoritative RFC-018 surface gate:
      surface ∈ {'instant', 'sample', 'digest', 'browse', 'live_jobs'}

    Enforces Claude's exact surface matrix:
      - DROP: excluded on ALL surfaces
      - REVIEW: Browse shows it; Digest / Instant / Sample / Live_Jobs exclude it
      - REMOTE_AMBIGUOUS: Browse/Digest keep it; Instant/Sample require company_id in india_verified_company_ids; Live_Jobs excludes it
      - Unfollowed Aggregator: Instant/Sample/Live_Jobs exclude it (followed exception kept!)
    """
    ver = get_rule_version()
    head, _ = split_role_head(title)
    follows = user_follows or set()
    verified_india = india_verified_company_ids or set()
    is_followed = bool(company_id and company_id in follows)

    geo = evaluate_geo_eligibility(title, location_raw)
    if not geo.allowed_for_india:
        return FilterResult(DECISION_DROP, geo.reason, ver, head)

    role = evaluate_role_purity(title, department)
    if role.decision == DECISION_DROP:
        return role

    # Aggregator rule
    if is_aggregator and not is_followed:
        if surface in ("instant", "sample", "live_jobs"):
            return FilterResult(DECISION_DROP, "aggregator_unfollowed", ver, head)

    # Ambiguous remote rule
    if geo.bucket == "remote_ambiguous":
        if surface in ("instant", "sample"):
            if not (company_id and company_id in verified_india):
                return FilterResult(DECISION_DROP, "remote_ambiguous_unverified_company", ver, head)
        elif surface == "live_jobs":
            return FilterResult(DECISION_DROP, "remote_ambiguous_excluded_live_jobs", ver, head)

    # Low-confidence APAC / pending multi-location rule
    if geo.bucket in ("apac_eligible", "unclassified_pending"):
        if surface in ("instant", "sample", "live_jobs"):
            return FilterResult(DECISION_DROP, geo.reason, ver, head)

    # REVIEW bucket surface policy
    if role.decision == DECISION_REVIEW:
        if surface == "browse":
            return role
        return FilterResult(DECISION_DROP, f"review_excluded_{surface}:{role.reason}", ver, head)

    return role
