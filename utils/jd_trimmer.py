"""
Heading-aware Job Description boilerplate trimmer (pure Python, zero LLM cost).

Safety-first design:
  1. Never touches JDs shorter than 1,200 characters.
  2. Splits strictly on standalone short heading lines (4-70 chars).
  3. Only removes explicitly listed non-job boilerplate sections
     (EEO/DEI, accommodations, privacy notices, recruiter/fraud warnings,
     social links, and optionally About <Company> / Benefits).
  4. Hard content guard: never drops a section containing salary, YOE,
     or citizenship/ITAR/clearance signals.
  5. Safety valve: aborts trimming if result is < 400 chars OR > 75% removed.
"""
from __future__ import annotations

import re

MIN_JD_LENGTH_TO_TRIM = 1200
MIN_TRIMMED_LENGTH = 400
MAX_DROP_RATIO = 0.75

# Content signals that protect a section from EVER being dropped
_PROTECTED_CONTENT_RE = re.compile(
    r"(?:"
    r"₹|\blpa\b|\bctc\b|\$\s*\d[\d,]*(?:\.\d+)?k?\b"
    r"|\bsalary\b|\bcompensation\b|\bbase\s+pay\b|\bpay\s+range\b"
    r"|\b\d+\s*(?:\+|[-–]\s*\d+)?\s*(?:years?|yrs?)\b"
    r"|\bitar\b|\bsecurity\s+clearance\b|\bsecret\s+clearance\b|\btop\s+secret\b|\bts/sci\b"
    r"|\bu\.?s\.?\s+citizen\b|\bunited\s+states\s+citizen\b"
    r")",
    re.IGNORECASE,
)

# Headings that confirm the JD has real role/requirements content elsewhere
_KEEP_HEADING_RE = re.compile(
    r"\b(?:"
    r"about\s+(?:the|this|your)\s+(?:role|job|position|opportunity|team)\b|the\s+(?:role|team)|"
    r"about\s+this\s+team\s+and\s+role|"
    r"responsibilities|what\s+you.?ll\s+do|what\s+you.?ll\s+be\s+doing|your\s+role|"
    r"qualifications|requirements|what\s+we.?re\s+looking\s+for|who\s+you\s+are|"
    r"skills|experience|must[- ]have|nice[- ]to[- ]have|preferred|basic\s+qualifications|"
    r"itar|clearance|compensation|salary|pay\s+range|location|role\s+overview|job\s+summary|"
    r"key\s+deliverables|day[- ]to[- ]day|how\s+you.?ll\s+contribute|tech\s+stack"
    r")\b",
    re.IGNORECASE,
)

# Always-safe non-job boilerplate headings
_DROP_ALWAYS_RE = re.compile(
    r"^(?:"
    r"(?:our\s+commitment\s+to\s+)?(?:diversity|equity|inclusion|dei|de&i)\b.*"
    r"|equal\s+(?:employment\s+)?opportunity(?:\s+employer)?\b.*"
    r"|eeo(?:\s+statement)?\b.*"
    r"|affirmative\s+action\b.*"
    r"|non[- ]discrimination\b.*"
    r"|(?:reasonable|disability|workplace)\s+accommodations?\b.*"
    r"|accommodations?\b.*"
    r"|(?:applicant|candidate|data|global)?\s*privacy(?:\s+(?:notice|policy|statement))?\b.*"
    r"|notice\s+to\s+(?:recruiters|agencies|staffing|candidates)\b.*"
    r"|unsolicited\s+resumes?\b.*"
    r"|(?:recruiting|recruitment|job)\s+scam\b.*|fraud\s+alert\b.*"
    r"|want\s+to\s+keep\s+up\s+with\s+our\s+latest\s+updates\??"
    r"|follow\s+us(?:\s+on)?\b.*"
    r"|for\s+more\s+information,?\s+visit\b.*"
    r"|stay\s+connected\b.*"
    r")$",
    re.IGNORECASE,
)

# Company-overview headings: dropped ONLY if another _KEEP_HEADING_RE section exists
_DROP_ABOUT_COMPANY_RE = re.compile(
    r"^(?:"
    r"about\s+(?!the\s+|this\s+|your\s+|you\b)[a-z0-9][a-z0-9 .&'’-]{1,42}"
    r"|who\s+we\s+are"
    r"|our\s+(?:company|mission|story|values|global\s+structure|culture)"
    r")$",
    re.IGNORECASE,
)

# Benefits/perks headings: dropped ONLY if no salary/comp/YOE/ITAR signal appears in body
_DROP_BENEFITS_RE = re.compile(
    r"^(?:"
    r"(?:our\s+)?benefits(?:\s*(?:&|and)\s*perks)?"
    r"|perks(?:\s*(?:&|and)\s*benefits)?"
    r"|what\s+we\s+offer"
    r"|employee\s+benefits"
    r"|why\s+join\s+us\??"
    r")$",
    re.IGNORECASE,
)

_MD_PREFIX_RE = re.compile(r"^[#>*_\-\s]+")
_TRAILING_DECOR_RE = re.compile(r"[:*_\-\s\u00a0]+$")


def _normalize_heading_candidate(line: str) -> str | None:
    """Return cleaned heading text if line looks like a standalone heading, else None."""
    raw = line.replace("\u00a0", " ").strip()
    if not raw:
        return None
    # Reject bullet list sentences or prose ending with period/comma/semicolon
    if raw.endswith((".", ",", ";")):
        return None
    # Allow explicit markdown heading or short bold heading
    is_md = raw.startswith("#") or (raw.startswith("**") and raw.endswith("**"))
    cleaned = _TRAILING_DECOR_RE.sub("", _MD_PREFIX_RE.sub("", raw)).strip()
    if len(cleaned) < 4 or len(cleaned) > 70:
        return None
    if not is_md and cleaned.count(" ") > 10:
        return None
    return cleaned


def _classify_heading(heading: str) -> str:
    """Return 'keep', 'drop_always', 'drop_about', 'drop_benefits', or 'neutral'."""
    if _KEEP_HEADING_RE.search(heading):
        return "keep"
    if _DROP_ALWAYS_RE.match(heading):
        return "drop_always"
    if _DROP_ABOUT_COMPANY_RE.match(heading):
        return "drop_about"
    if _DROP_BENEFITS_RE.match(heading):
        return "drop_benefits"
    return "neutral"


def trim_job_description(text: str) -> tuple[str, dict]:
    """
    Remove clearly marked non-job boilerplate sections from a JD.
    Returns (trimmed_text, stats_dict).
    """
    orig = (text or "").strip()
    orig_len = len(orig)
    stats = {
        "trimmed": False,
        "orig_chars": orig_len,
        "final_chars": orig_len,
        "dropped_sections": [],
        "reason": "skipped_short" if orig_len < MIN_JD_LENGTH_TO_TRIM else "no_drop_sections",
    }
    if orig_len < MIN_JD_LENGTH_TO_TRIM:
        return orig, stats

    lines = orig.splitlines()
    sections: list[tuple[str | None, str, list[str]]] = []
    cur_heading: str | None = None
    cur_kind = "neutral"
    cur_lines: list[str] = []

    for line in lines:
        cand = _normalize_heading_candidate(line)
        kind = _classify_heading(cand) if cand else "neutral"
        if cand and kind != "neutral":
            if cur_lines or cur_heading is not None:
                sections.append((cur_heading, cur_kind, cur_lines))
            cur_heading = cand
            cur_kind = kind
            cur_lines = [line]
        else:
            cur_lines.append(line)

    if cur_lines or cur_heading is not None:
        sections.append((cur_heading, cur_kind, cur_lines))

    has_keep_section = any(kind == "keep" for _, kind, _ in sections)

    kept_parts: list[str] = []
    dropped: list[str] = []

    for heading, kind, sec_lines in sections:
        body = "\n".join(sec_lines)
        should_drop = False
        if kind == "drop_always":
            should_drop = True
        elif kind == "drop_about" and has_keep_section:
            should_drop = True
        elif kind == "drop_benefits" and has_keep_section:
            should_drop = True

        if should_drop and _PROTECTED_CONTENT_RE.search(body):
            should_drop = False

        if should_drop:
            dropped.append(heading or kind)
        else:
            kept_parts.append(body)

    if not dropped:
        return orig, stats

    trimmed = re.sub(r"\n{3,}", "\n\n", "\n".join(kept_parts)).strip()
    new_len = len(trimmed)

    # Hard safety valve: never strip aggressively or leave too little text
    if new_len < MIN_TRIMMED_LENGTH or (orig_len - new_len) / orig_len > MAX_DROP_RATIO:
        stats["reason"] = "safety_valve_aborted"
        return orig, stats

    stats["trimmed"] = True
    stats["final_chars"] = new_len
    stats["dropped_sections"] = dropped
    stats["reason"] = "trimmed"
    return trimmed, stats


def strip_jd_boilerplate(text: str) -> str:
    """Convenience wrapper returning only the safely trimmed JD string."""
    trimmed, _ = trim_job_description(text)
    return trimmed
