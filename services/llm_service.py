"""
AI Cover Letter Generation via NVIDIA NIM API (OpenAI-compatible).

Uses two separate API keys for Llama 3 8B (Fast) and 70B (Quality).
Rate limit: 40 RPM per model, no daily cap.
"""
import asyncio
from enum import Enum
from openai import AsyncOpenAI
from loguru import logger
from config import settings


class LLMMode(Enum):
    FAST = "fast"       # GPT-OSS 20B
    QUALITY = "quality"  # GPT-OSS 120B


def get_mode_for_plan(plan: str) -> LLMMode:
    """Determine which model a user can access based on their plan."""
    if plan in ("proplus", "premium"):
        return LLMMode.QUALITY
    return LLMMode.FAST


import re
import time

_key_cooldowns = {}
_dead_keys: set[str] = set()
_rr_index_8b = 0
_rr_index_70b = 0

_DEAD_KEY_PHRASES = (
    "organization has been restricted",
    "account has been deactivated",
    "invalid_api_key",
    "invalid api key",
)


def _select_live_keys_and_model(mode: LLMMode) -> tuple[list[str], str, bool]:
    """Return active (non-dead) API keys and model for the given LLMMode."""
    if mode == LLMMode.QUALITY:
        keys_str = settings.NVIDIA_API_KEY_70B
        model = settings.NVIDIA_MODEL_70B
        is_8b = False
    else:
        keys_str = settings.NVIDIA_API_KEY_8B
        model = settings.NVIDIA_MODEL_8B
        is_8b = True

    keys = [k.strip() for k in keys_str.split(",") if k.strip()]
    if not keys:
        raise ValueError("No API keys configured.")
    live_keys = [k for k in keys if k not in _dead_keys]
    if not live_keys:
        raise RuntimeError("All configured LLM API keys are restricted or invalid.")
    return live_keys, model, is_8b


def _handle_llm_key_error(client, err: Exception) -> str:
    """
    Classify API key errors and update key state:
    - 'rate_limit': puts key into temporary cooldown
    - 'dead_key': blacklists restricted/unauthorized key from rotation
    - 'other': non-key transient/parse error
    """
    err_str = str(err)
    err_lower = err_str.lower()
    used_key = getattr(client, "_used_api_key", None)
    status_code = getattr(err, "status_code", None)

    if status_code in (401, 403) or any(phrase in err_lower for phrase in _DEAD_KEY_PHRASES):
        if used_key:
            _dead_keys.add(used_key)
        logger.error(
            f"Disabling restricted/invalid LLM key ending in ...{used_key[-6:] if used_key else '??'}: {err_str}"
        )
        return "dead_key"

    if status_code == 429 or "429" in err_str or "rate limit" in err_lower:
        match = re.search(r"try again in ([\d\.]+)s", err_str)
        wait_sec = float(match.group(1)) if match else 15.0
        if used_key:
            _key_cooldowns[used_key] = time.time() + wait_sec + 1.0
        logger.warning(
            f"LLM Rate limit hit on key ending in ...{used_key[-6:] if used_key else '??'}. Key cooldown {wait_sec + 1.0:.1f}s."
        )
        return "rate_limit"

    return "other"


def _get_client(mode: LLMMode, timeout: float = 60.0) -> tuple[AsyncOpenAI, str]:
    """Get the appropriate OpenAI client and model name for the mode. Supports round-robin multi-key."""
    global _rr_index_8b, _rr_index_70b

    keys, model, is_8b = _select_live_keys_and_model(mode)
    now = time.time()
    start_idx = _rr_index_8b if is_8b else _rr_index_70b

    selected_key = None
    for i in range(len(keys)):
        idx = (start_idx + i) % len(keys)
        candidate = keys[idx]
        if _key_cooldowns.get(candidate, 0.0) < now:
            selected_key = candidate
            if is_8b:
                _rr_index_8b = (idx + 1) % len(keys)
            else:
                _rr_index_70b = (idx + 1) % len(keys)
            break

    if not selected_key:
        # All live keys on cooldown, pick the one freeing up earliest to avoid crashing
        selected_key = min(keys, key=lambda k: _key_cooldowns.get(k, 0.0))

    client = AsyncOpenAI(
        base_url=settings.NVIDIA_BASE_URL,
        api_key=selected_key,
        timeout=timeout,
        max_retries=0,
    )
    client._used_api_key = selected_key
    return client, model


async def _get_available_client(mode: LLMMode, timeout: float = 60.0) -> tuple[AsyncOpenAI, str]:
    """
    Get the next available OpenAI client using round-robin.
    If all live keys are on cooldown, waits/sleeps until the earliest key becomes available.
    Raises RuntimeError immediately if all configured keys are marked dead/restricted.
    """
    global _rr_index_8b, _rr_index_70b

    while True:
        keys, model, is_8b = _select_live_keys_and_model(mode)
        now = time.time()
        start_idx = _rr_index_8b if is_8b else _rr_index_70b

        selected_key = None
        for i in range(len(keys)):
            idx = (start_idx + i) % len(keys)
            candidate = keys[idx]
            if _key_cooldowns.get(candidate, 0.0) <= now:
                selected_key = candidate
                if is_8b:
                    _rr_index_8b = (idx + 1) % len(keys)
                else:
                    _rr_index_70b = (idx + 1) % len(keys)
                break

        if selected_key:
            client = AsyncOpenAI(
                base_url=settings.NVIDIA_BASE_URL,
                api_key=selected_key,
                timeout=timeout,
                max_retries=0,
            )
            client._used_api_key = selected_key
            return client, model

        # All live keys are currently cooling down. Pause and wait!
        earliest_expiry = min(_key_cooldowns.get(k, 0.0) for k in keys)
        wait_seconds = max(0.5, earliest_expiry - now)
        logger.info(f"⏳ All {len(keys)} LLM keys are on cooldown. Pausing scraper for {wait_seconds + 0.5:.1f}s until next key is ready...")
        await asyncio.sleep(wait_seconds + 0.5)


# Role display names for prompt injection
ROLE_DISPLAY_NAMES: dict[str, str] = {
    "frontend": "frontend development",
    "backend": "backend development",
    "fullstack": "full stack development",
    "devops": "DevOps and cloud engineering",
    "mobile": "mobile app development",
    "data": "data science and machine learning",
    "other": "software engineering",
}

ROLE_STRENGTHS: dict[str, str] = {
    "frontend": "UI quality, component architecture, performance, responsive design, accessibility, or state management",
    "backend": "API design, database optimization, system scalability, security, or microservices architecture",
    "fullstack": "end-to-end feature delivery, API integration, database design, or full product ownership",
    "devops": "CI/CD pipelines, infrastructure-as-code, containerization, cloud cost optimization, or observability",
    "mobile": "app performance, offline capability, platform-specific UX, or cross-platform architecture",
    "data": "model accuracy, data pipeline design, feature engineering, experimentation, or business impact of insights",
    "other": "technical problem-solving, system design, code quality, or cross-functional collaboration",
}


def get_system_prompt(user_role: str = "frontend") -> str:
    """Build a role-specific system prompt for cover letter generation."""
    role_name = ROLE_DISPLAY_NAMES.get(user_role, "software engineering")
    role_strengths = ROLE_STRENGTHS.get(user_role, ROLE_STRENGTHS["other"])
    return f"""You are an expert tech cover letter writer specializing in {role_name} roles for freshers and early-career developers.
Write a concise, high-impact, first-person cover letter (MAXIMUM 150-200 words).
CRITICAL RULES:
- Highlight the candidate's core strengths based on their years of experience. For freshers, frame their projects as real experience. For experienced developers, emphasize their professional impact.
- DO NOT INCLUDE ANY HEADINGS, TITLES, OR SUBJECT LINES. Start directly with the first paragraph.
- NEVER start with "As a seasoned...", "I am writing to express...", or any generic opening. Start with a strong hook about what they've built and why it fits this role.
- Emphasize role-specific strengths: {role_strengths} — whichever the resume shows.
- Be specific about the candidate's projects or skills matching the job's requirements. Show what they built, not just what they know.
- Highlight 1-2 specific, concrete projects or achievements.
- DO NOT INCLUDE ANY PREAMBLES, INTROS, OR GREETINGS (like "Here is your cover letter:").
- DO NOT include addresses, dates, or "Dear Hiring Manager" header.
- Output ONLY the raw cover letter body text, starting immediately with the first sentence."""


# Legacy constant kept for any code still referencing SYSTEM_PROMPT directly
SYSTEM_PROMPT = get_system_prompt("frontend")


TONE_PROMPTS = {
    "formal": "Write in a professional, direct, and confident tone.",
    "friendly": "Write in a warm, approachable, but highly professional tone.",
    "concise": "Write an ultra-short, punchy version (100-150 words). Get straight to the value.",
}


async def generate_cover_letter(
    resume_text: str,
    job_description: str,
    mode: LLMMode = LLMMode.FAST,
    tone: str = "formal",
    user_role: str = "frontend",
) -> str:
    """
    Generate a tailored cover letter using Groq API (8B / Qwen pool).
    Uses the NVIDIA_API_KEY_8B pool with 5 Groq keys and round-robin cycling across all tiers.

    Args:
        resume_text: Extracted text from user's resume
        job_description: Job posting text or description
        mode: Kept for signature compatibility; uses 8B multi-key pool for all tiers
        tone: formal, friendly, or concise
        user_role: The user's selected role stream (e.g. frontend, backend, devops)

    Returns:
        Generated cover letter text

    Raises:
        Exception on API failure after retries
    """
    tone_instruction = TONE_PROMPTS.get(tone, TONE_PROMPTS["formal"])
    system_prompt = get_system_prompt(user_role)

    user_message = f"""Resume:
{resume_text[:2000]}

Job Description:
{job_description[:2500]}

{tone_instruction}

Write the cover letter now:"""

    max_attempts = 5
    for attempt in range(max_attempts):
        # Always get a client from the FAST (8B) pool with 5 Groq keys via round-robin
        client, model = _get_client(LLMMode.FAST, timeout=30.0)
        try:
            logger.info(f"Generating cover letter with {model} (attempt {attempt + 1})")

            response = await client.chat.completions.create(
                model=model,
                messages=[
                    {"role": "system", "content": system_prompt},
                    {"role": "user", "content": user_message},
                ],
                temperature=0.7,
                max_tokens=500,
                top_p=1,
            )

            result = response.choices[0].message.content.strip()
            logger.info(f"Cover letter generated: {len(result)} chars")
            return result

        except Exception as e:
            kind = _handle_llm_key_error(client, e)
            if kind in ("rate_limit", "dead_key"):
                continue

            logger.error(f"LLM API error during cover letter gen (attempt {attempt + 1}): {e}")
            if attempt < max_attempts - 1:
                await asyncio.sleep(1)
            else:
                raise

    # Should not reach here, but fallback
    raise RuntimeError("Cover letter generation failed after retries")


def get_fallback_cover_letter(job_title: str, company: str) -> str:
    """
    Jinja2-style template fallback when API is completely down.
    Returns a basic template the user can customize.
    """
    return f"""I am writing to express my interest in the {job_title} position at {company}.

With my experience in frontend development, I believe I would be a strong addition to your team. My skills in building responsive, performant web applications align well with the requirements of this role.

I would welcome the opportunity to discuss how my background and skills would benefit {company}. I look forward to hearing from you.

[⚠️ This is a template (our AI service is temporarily unavailable). Please personalize this before sending.]"""


def get_mode_display(mode: LLMMode) -> str:
    """Get user-friendly display text for the LLM mode."""
    if mode == LLMMode.QUALITY:
        return "✨ Quality Mode (GPT-OSS 120B)"
    return "⚡ Fast Mode (GPT-OSS 20B)"


ATS_SYSTEM_PROMPT = """You are an expert Tech Recruiter and ATS system that compares a candidate's resume to a job description with strict, literal accuracy.

## THE GOLDEN RULE — READ THIS FIRST:
A skill can ONLY go into "matching_keywords" or "tech_found" if it is EXPLICITLY mentioned in the resume text.
NEVER infer, assume, or guess. If Redux is not written in the resume, it is MISSING. Period.
Knowing React does NOT mean the candidate knows Redux. Knowing JavaScript does NOT mean they know TypeScript.
Every skill must have explicit textual evidence in the resume to be counted as matched.

## INSTRUCTIONS:
- Scan the JD for every concrete skill, library, tool, and technology it mentions.
- For EACH one, check if it literally appears in the resume text. If yes -> tech_found. If no -> missing_hard_skills.
- missing_hard_skills: specific named tools, libraries, frameworks the JD requires but are absent from the resume (e.g., Redux, Vite, D3.js, PWA, PostgreSQL).
- missing_soft_tech_skills: methodological/conceptual gaps (e.g., CI/CD, Agile, performance optimization, accessibility practices).
- matching_keywords: skills the resume has that are relevant to the JD — max 8 items.
- Do NOT penalize for missing backend/DevOps skills unless the JD explicitly lists them as required.
- IGNORE generic soft skills like "leadership", "creative", "passionate".
- Be honest and precise. The user needs accurate gaps to improve their resume.

You must return EXACTLY and ONLY valid JSON matching this schema:
{
  "matching_keywords": [<max 8 skills the resume explicitly has that match the JD>],
  "missing_hard_skills": [<specific tools/libraries/frameworks in the JD but NOT found in the resume>],
  "missing_soft_tech_skills": [<conceptual/methodological gaps e.g. CI/CD, Agile, accessibility>],
  "tech_found": [<exact tools explicitly in BOTH the resume and JD>],
  "suggestions": [<2-3 sentences of honest, specific, actionable advice. Name actual things to build or learn.>]
}

No markdown wrappers, no code blocks, just raw JSON."""

async def generate_ats_analysis(
    resume_text: str,
    job_description: str,
    mode: LLMMode = LLMMode.QUALITY,
) -> str:
    """
    Generate ATS analysis JSON using NVIDIA NIM API.
    """
    client, model = _get_client(mode)

    user_message = f"""Resume:
{resume_text[:2500]}

Job Description:
{job_description[:2000]}

Analyze the match and provide the JSON:"""

    import re
    for attempt in range(2):
        try:
            logger.info(f"Generating ATS analysis with {model} (attempt {attempt + 1})")

            response = await client.chat.completions.create(
                model=model,
                messages=[
                    {"role": "system", "content": ATS_SYSTEM_PROMPT},
                    {"role": "user", "content": user_message},
                ],
                temperature=0.1,  # Low temperature for strict JSON adherence
                max_tokens=2000,
                top_p=1,
            )

            result = response.choices[0].message.content.strip()
            
            # Robust JSON extraction: Find the first { and last }
            json_match = re.search(r"\{.*\}", result, re.DOTALL)
            if json_match:
                result = json_match.group(0)

            return result

        except Exception as e:
            logger.error(f"LLM ATS API error (attempt {attempt + 1}): {e}")
            if attempt == 0:
                await asyncio.sleep(2)
            else:
                raise

    raise RuntimeError("ATS generation failed after retries")


async def check_resume_parseable(resume_text: str) -> bool:
    """
    Quick sanity check — uses the fast 8B model to determine if the raw resume
    text is structured enough for the AI to extract experience/project bullets.

    Returns True if parseable, False if the layout is too complex (columns, tables, etc.)
    This runs in ~3 seconds and costs a fraction of a full extraction.
    """
    client, model = _get_client(LLMMode.FAST, timeout=20.0)

    # Only check the first 2000 chars — enough to detect structure
    snippet = resume_text[:2000]

    prompt = (
        "You are a basic resume sanity checker. You will receive raw text extracted from a PDF resume.\n\n"
        "Because our extraction system already handles multi-column layouts, your ONLY job is to verify that the PDF is not completely corrupted or unreadable.\n\n"
        "Answer NO if:\n"
        "- The text is literally unreadable gibberish, random symbols, or completely fragmented letters without real words.\n"
        "- It is clearly not a resume at all.\n\n"
        "Answer YES if:\n"
        "- You can see normal readable English words, names, skills, or job experience, even if the formatting is a bit strange.\n\n"
        "Reply with ONLY the single word YES or NO. Nothing else."
    )

    try:
        response = await client.chat.completions.create(
            model=model,
            messages=[
                {"role": "system", "content": prompt},
                {"role": "user", "content": f"Resume text:\n{snippet}"},
            ],
            temperature=0.0,
            max_tokens=50,
            extra_body={"reasoning_effort": "low"},
        )
        answer = response.choices[0].message.content.strip().upper()
        logger.info(f"Resume parseability check: {answer}")
        return "YES" in answer
    except Exception as e:
        logger.warning(f"Resume parseability check failed (defaulting to True): {e}")
        # Default to True on failure — don't block user from uploading
        return True


RESUME_EXTRACTION_SYSTEM_PROMPT = """You are a faithful resume data-entry clerk. Your ONLY job is to lift information out of the resume text and place it into a JSON structure. You are NOT a writer, editor, or advisor.

GOLDEN RULE — READ THIS FIRST:
Copy bullet points WORD-FOR-WORD exactly as they appear in the resume. Do NOT rephrase, summarize, shorten, or "improve" them. Treat each bullet like a legal document you are transcribing. Changing even one word is a critical failure.

CRITICAL RULES:
- Return ONLY valid JSON, no markdown, no code blocks, just raw JSON.
- CRITICAL JSON RULE: Ensure all internal double quotes inside strings are correctly escaped (e.g., \" ). Do NOT forget any commas between properties.
- If a field is not present, use null or an empty array [].
- For links: check both the text content AND any section labelled "[EMBEDDED LINKS FROM PDF]" at the bottom.
- GitHub links usually contain "github.com". LinkedIn links contain "linkedin.com". Project live links contain vercel.app, netlify.app, or a custom domain.
- Escape ALL special LaTeX characters in text: & → \\&, % → \\%, $ → \\$, # → \\#, _ → \\_, { → \\{, } → \\}, ~ → \\textasciitilde{}, ^ → \\textasciicircum{}
- Include ALL projects found — do NOT drop any project. Extract every single one.
- For experience: include ALL formal employment, internships, and organization-based roles.
- For projects: include ALL personal, academic, open-source, and side projects without a formal employer.
- CRITICAL: Do NOT duplicate entries. If an entry is classified as "experience", DO NOT extract it again under "projects". Every entry must be unique to its proper category.

Return JSON in EXACTLY this format:
{
  "name": "Full Name",
  "headline": "Role Title (e.g. Frontend Developer)",
  "email": "email@example.com",
  "phone": "+91-XXXXXXXXXX or null",
  "github": "https://github.com/username or null",
  "linkedin": "https://linkedin.com/in/username or null",
  "education": [
    {
      "institution": "University Name",
      "degree": "Bachelor of Technology",
      "years": "2021--2025"
    }
  ],
  "experience": [
    {
      "company": "Company Name",
      "title": "Job Title",
      "duration": "Month Year -- Month Year",
      "link": "https://live-link-or-null",
      "bullets": ["Exact word-for-word copy of bullet 1.", "Exact word-for-word copy of bullet 2."]
    }
  ],
  "projects": [
    {
      "name": "Project Name",
      "duration": "Month Year -- Present",
      "live_link": "https://live-url-or-null",
      "code_link": "https://github-url-or-null",
      "bullets": ["Exact word-for-word copy of bullet 1.", "Exact word-for-word copy of bullet 2."]
    }
  ],
  "skills": [
    {"category": "Frontend Engineering", "items": "React, Next.js, TypeScript"},
    {"category": "Backend & Tools", "items": "Node.js, PostgreSQL, Git"}
  ],
  "coding_profiles": [
    {"platform": "LeetCode", "link": "https://leetcode.com/...", "stats": "400+ problems solved | max rating 1750"}
  ]
}"""


async def extract_resume_json(resume_text: str) -> dict:
    """
    Parse raw resume text (including embedded URLs section) into a structured dict
    ready to be injected into the LaTeX Jinja2 template.

    Args:
        resume_text: Full extracted text from PDF (including [EMBEDDED LINKS FROM PDF] section)

    Returns:
        Parsed resume dict, or raises RuntimeError on failure
    """
    import json as _json
    # Resume extraction produces a large JSON output — give it a longer timeout
    client, model = _get_client(LLMMode.QUALITY, timeout=90.0)

    user_message = f"""Parse this resume into the exact JSON format specified:

{resume_text[:12000]}

Return the JSON now:"""

    for attempt in range(2):
        try:
            logger.info(f"Extracting resume JSON with {model} (attempt {attempt + 1})")
            response = await client.chat.completions.create(
                model=model,
                messages=[
                    {"role": "system", "content": RESUME_EXTRACTION_SYSTEM_PROMPT},
                    {"role": "user", "content": user_message},
                ],
                temperature=0.0,
                max_tokens=5000,
                extra_body={"reasoning_effort": "low"},
                top_p=1,
            )
            import re
            result = response.choices[0].message.content.strip()
            match = re.search(r"\{.*\}", result, re.DOTALL)
            if match:
                result = match.group(0).strip()
            
            try:
                data = _json.loads(result)
            except _json.JSONDecodeError as je:
                logger.warning(f"JSON syntax error: {je}. Attempting auto-repair with LLM...")
                fast_client, fast_model = _get_client(LLMMode.FAST)
                repair_prompt = f"The following JSON string is invalid. Fix the syntax errors (like missing commas or unescaped quotes) and return ONLY the valid raw JSON. Do not change the content.\n\n{result}"
                repair_res = await fast_client.chat.completions.create(
                    model=fast_model,
                    messages=[{"role": "user", "content": repair_prompt}],
                    temperature=0.0,
                    max_tokens=3000
                )
                repaired = repair_res.choices[0].message.content.strip()
                import re
                match = re.search(r"\{.*\}", repaired, re.DOTALL)
                if match:
                    repaired = match.group(0).strip()
                data = _json.loads(repaired)
                
            logger.info(f"Resume JSON extracted: {len(data.get('projects', []))} projects, {len(data.get('experience', []))} jobs")
            return data
        except Exception as e:
            logger.error(f"Resume JSON extraction failed: {e}")
            if attempt == 0:
                await asyncio.sleep(2)
            else:
                error_str = str(e).lower()
                raise RuntimeError(f"Resume extraction failed: {'LLM timeout' if 'timeout' in error_str or 'timed out' in error_str else 'parsing error'}")

    raise RuntimeError("Resume extraction failed after retries")


BULLET_OPTIMIZATION_SYSTEM_PROMPT = """You are an expert ATS resume optimizer. You will be given a list of bullet points from a candidate's resume, a job description, and a list of missing ATS keywords.

Your task is to produce a DIFF PATCH — a tiny list of surgical replacements. You are NOT rewriting the entire resume.

## STEP 1: Quality Audit
Read all the bullets. Identify any bullets that are genuinely poorly written:
- Poorly written = passive voice ("was responsible for"), vague ("worked on stuff"), or has zero technical detail.
- Well-written = starts with a strong action verb, is specific, mentions technologies or metrics.
- For EACH poorly written bullet: write a new, improved version that MUST preserve every single technical keyword, tool, and metric from the original. Just fix the grammar and structure.
- For EACH well-written bullet: DO NOT touch it at all.

## STEP 2: Keyword Weave (max 1-2 bullets total)
From all bullets (original or improved), find the 1 or 2 most logically relevant ones to weave the missing ATS keywords into naturally.
- Weave organically into the sentence structure. Do NOT tack on at the end.
- GOOD: "Engineered a Next.js PWA using Zustand for state management, enforcing accessibility-driven development."
- BAD: "Engineered an installable Next.js PWA, incorporating accessibility-driven development."

## OUTPUT FORMAT — CRITICAL:
Return ONLY a JSON object with a single key "replacements" containing an array.
Each item in the array represents ONE bullet you changed (quality fix OR keyword weave).
Only include bullets you actually changed. If a bullet was already perfect and needed no changes, do NOT include it.

{
  "replacements": [
    {
      "original": "The exact original bullet text, copied character-for-character.",
      "improved": "The new improved bullet text with keywords woven in."
    }
  ]
}

If no changes are needed at all, return: {"replacements": []}
No markdown. No code blocks. Raw JSON only."""


async def optimize_resume_bullets(resume_json: dict, job_description: str, missing_keywords: list[str]) -> dict:
    """
    Uses a Diff-Patch approach to apply surgical improvements to resume bullets.
    The AI only outputs a list of (original -> improved) replacements.
    Python then applies those replacements, making it impossible for the AI to
    accidentally delete or hallucinate content across the rest of the resume.

    Args:
        resume_json: Structured resume dict from extract_resume_json()
        job_description: The target job description text
        missing_keywords: List of missing soft-tech keywords from the ATS analyzer

    Returns:
        Updated resume_json with only the patched bullet points changed
    """
    import json as _json
    import copy

    # Collect ALL bullets with metadata so we can patch by exact text match
    all_bullets: list[str] = []
    for exp in resume_json.get("experience", []):
        all_bullets.extend(exp.get("bullets", []))
    for proj in resume_json.get("projects", []):
        all_bullets.extend(proj.get("bullets", []))

    if not all_bullets:
        logger.warning("No bullets found in resume — skipping optimization")
        return resume_json

    keywords_str = ", ".join(missing_keywords) if missing_keywords else "general ATS optimization"

    user_message = f"""Here are all the bullet points from the candidate's resume (one per line, numbered):

{chr(10).join(f'{i+1}. {b}' for i, b in enumerate(all_bullets))}

Job Description:
{job_description[:1500]}

Missing ATS keywords to weave in: {keywords_str}

Apply your two-step process and return the diff patch JSON:"""

    client, model = _get_client(LLMMode.QUALITY, timeout=90.0)

    for attempt in range(2):
        try:
            logger.info(f"Generating bullet diff-patch with {model} (attempt {attempt + 1})")
            response = await client.chat.completions.create(
                model=model,
                messages=[
                    {"role": "system", "content": BULLET_OPTIMIZATION_SYSTEM_PROMPT},
                    {"role": "user", "content": user_message},
                ],
                temperature=0.3,
                max_tokens=1500,  # Much smaller — we only need the patch, not the full resume
                top_p=1,
            )
            result = response.choices[0].message.content.strip()
            if result.startswith("```json"):
                result = result[7:]
            if result.startswith("```"):
                result = result[3:]
            if result.endswith("```"):
                result = result[:-3]

            patch = _json.loads(result.strip())
            replacements = patch.get("replacements", [])

            if not replacements:
                logger.info("AI returned empty diff-patch — resume bullets are already optimal")
                return resume_json

            # Build a lookup map: original_text -> improved_text
            patch_map: dict[str, str] = {}
            for r in replacements:
                orig = r.get("original", "").strip()
                improved = r.get("improved", "").strip()
                if orig and improved and orig != improved:
                    patch_map[orig] = improved

            logger.info(f"Applying {len(patch_map)} bullet patch(es) via Python — rest of resume untouched")

            # Apply the patch: Python does a simple string match-and-replace
            # The AI cannot touch anything outside the patch_map
            final_json = copy.deepcopy(resume_json)

            def apply_patch_to_section(entries: list) -> list:
                for entry in entries:
                    new_bullets = []
                    for bullet in entry.get("bullets", []):
                        # Try exact match first
                        if bullet in patch_map:
                            new_bullets.append(patch_map[bullet])
                        else:
                            # Try trimmed match as a fallback
                            trimmed = bullet.strip()
                            new_bullets.append(patch_map.get(trimmed, bullet))
                    entry["bullets"] = new_bullets
                return entries

            final_json["experience"] = apply_patch_to_section(final_json.get("experience", []))
            final_json["projects"] = apply_patch_to_section(final_json.get("projects", []))

            logger.info("Diff-patch applied successfully — resume integrity preserved")
            return final_json

        except Exception as e:
            logger.error(f"Bullet diff-patch error (attempt {attempt + 1}): {e}")
            if attempt == 0:
                await asyncio.sleep(2)
            else:
                logger.warning("Returning original resume JSON as fallback")
                return resume_json

    return resume_json


OUTREACH_SYSTEM_PROMPT = """You are a world-class career coach and ghostwriter who crafts highly personalized, authentic outreach messages for job seekers.

You will receive:
- A candidate's resume text
- A job description
- A hiring manager's name and role

Your task is to generate outreach messages that feel genuine and human, not templated.
Reference specific details from the company, job, and candidate's background.

CRITICAL RULES:
- connection_note: MUST be under 200 characters. It is the LinkedIn connection request note. Be specific, reference the company or role. No emojis.
- linkedin_dm: 3-4 short paragraphs. Warm but professional. Reference 1 specific project from their resume that maps to this role.
- cold_email: Professional email. Include a subject line on the first line prefixed with "Subject: ". Then the body. 4-5 short paragraphs.
- NEVER use generic phrases like "I hope this message finds you well" or "I am writing to express my interest".
- Use the hiring manager's actual name and role. Address them directly.
- Return ONLY valid JSON. No markdown, no code blocks.

Return JSON in EXACTLY this format:
{
  "connection_note": "...",
  "linkedin_dm": "...",
  "cold_email": "Subject: [subject here]\\n\\n[email body here]"
}"""


async def generate_outreach_templates(
    resume_text: str,
    job_description: str,
    hm_name: str,
    hm_role: str,
    company: str,
    generate_linkedin: bool = True,
    generate_email: bool = True,
) -> dict:
    """
    Dynamically generate outreach templates based on available hiring manager data.

    Returns a dict with keys depending on what was requested:
      connection_note, linkedin_dm, cold_email
    """
    import json as _json

    fields_needed = []
    if generate_linkedin:
        fields_needed.extend(["connection_note", "linkedin_dm"])
    if generate_email:
        fields_needed.append("cold_email")

    if not fields_needed:
        return {}

    fields_schema = ", ".join(f'"{f}": "..."' for f in fields_needed)
    schema_note = f"Return ONLY these fields: {{{fields_schema}}}"

    client, model = _get_client(LLMMode.QUALITY, timeout=90.0)

    user_message = f"""Candidate Resume:
{resume_text[:2000]}

Job Description:
{job_description[:1500]}

Hiring Manager: {hm_name} ({hm_role}) at {company}

{schema_note}

Generate the outreach messages now:"""

    for attempt in range(2):
        try:
            logger.info(f"Generating outreach templates with {model} (attempt {attempt + 1})")
            response = await client.chat.completions.create(
                model=model,
                messages=[
                    {"role": "system", "content": OUTREACH_SYSTEM_PROMPT},
                    {"role": "user", "content": user_message},
                ],
                temperature=0.7,
                max_tokens=1200,
                top_p=1,
            )
            result = response.choices[0].message.content.strip()
            if result.startswith("```json"):
                result = result[7:]
            if result.startswith("```"):
                result = result[3:]
            if result.endswith("```"):
                result = result[:-3]

            data = _json.loads(result.strip(), strict=False)
            logger.info(f"Outreach templates generated: {list(data.keys())}")
            return data

        except Exception as e:
            logger.error(f"Outreach LLM error (attempt {attempt + 1}): {e}")
            if attempt == 0:
                await asyncio.sleep(2)
            else:
                logger.warning("Returning empty outreach templates as fallback")
                return {}

    return {}


_llm_cooldown_until = 0.0


def _parse_job_metadata_json(raw_text: str) -> dict:
    """
    Robust parser for job metadata JSON.
    Handles markdown code blocks, truncated JSON strings, and partial responses.
    """
    import json
    import re

    cleaned = raw_text.strip()
    # Strip markdown fences
    if cleaned.startswith("```json"):
        cleaned = cleaned[7:]
    elif cleaned.startswith("```"):
        cleaned = cleaned[3:]
    if cleaned.endswith("```"):
        cleaned = cleaned[:-3]
    cleaned = cleaned.strip()

    # 1. Try standard JSON extraction via outermost braces
    match = re.search(r'\{.*\}', cleaned, re.DOTALL)
    if match:
        try:
            return json.loads(match.group(0))
        except Exception:
            pass

    # 2. Try direct json.loads
    try:
        return json.loads(cleaned)
    except Exception:
        pass

    # 3. If truncated (e.g. missing closing quotes/brackets/braces), attempt auto-closing
    if cleaned.startswith("{"):
        test_str = cleaned
        if test_str.count('"') % 2 != 0:
            test_str += '"'
        if test_str.count('[') > test_str.count(']'):
            test_str += ']'
        if test_str.count('{') > test_str.count('}'):
            test_str += '}'
        try:
            return json.loads(test_str)
        except Exception:
            pass

    # 4. Fallback: Regex extraction from partial output
    data = {}
    skills_match = re.search(r'"skills"\s*:\s*\[(.*?)(\]|$)', cleaned, re.DOTALL)
    if skills_match:
        items = re.findall(r'"([^"]+)"', skills_match.group(1))
        data["skills"] = [i.strip() for i in items if i.strip()]

    yoe_match = re.search(r'"min_yoe"\s*:\s*(\d+)', cleaned)
    if yoe_match:
        data["min_yoe"] = int(yoe_match.group(1))

    max_yoe_match = re.search(r'"max_yoe"\s*:\s*(\d+)', cleaned)
    if max_yoe_match:
        data["max_yoe"] = int(max_yoe_match.group(1))

    sal_match = re.search(r'"salary"\s*:\s*"([^"]+)"', cleaned)
    if sal_match:
        data["salary"] = sal_match.group(1).strip()

    wpt_match = re.search(r'"workplace_type"\s*:\s*"([^"]+)"', cleaned)
    if wpt_match:
        data["workplace_type"] = wpt_match.group(1).strip()

    cat_match = re.search(r'"role_category"\s*:\s*"([^"]+)"', cleaned)
    if cat_match:
        data["role_category"] = cat_match.group(1).strip()

    sum_match = re.search(r'"role_summary"\s*:\s*"([^"]+)"', cleaned)
    if sum_match:
        data["role_summary"] = sum_match.group(1).strip()

    ff_match = re.search(r'"is_fresher_friendly"\s*:\s*(true|false)', cleaned, re.IGNORECASE)
    if ff_match:
        data["is_fresher_friendly"] = (ff_match.group(1).lower() == "true")

    if data.get("skills") or "min_yoe" in data:
        return data

    raise ValueError(f"No JSON structure found in LLM response: {repr(raw_text[:120])}")


def _infer_fallback_skills(title: str, description: str) -> list[str]:
    """
    Emergency fallback if LLM returned 0 skills:
    Scan common tech keywords from title and full description.
    Never returns an empty list.
    """
    import re
    text = f"{title} {description}".lower()
    common_skills = [
        ("python", "Python"), ("javascript", "JavaScript"), ("typescript", "TypeScript"),
        ("java", "Java"), ("c++", "C++"), ("c#", "C#"), ("golang", "Go"), ("go lang", "Go"),
        ("rust", "Rust"), ("ruby", "Ruby"), ("php", "PHP"), ("swift", "Swift"), ("kotlin", "Kotlin"),
        ("react", "React"), ("node", "Node.js"), ("angular", "Angular"), ("vue", "Vue.js"),
        ("next.js", "Next.js"), ("fastapi", "FastAPI"), ("django", "Django"), ("spring", "Spring Boot"),
        ("docker", "Docker"), ("kubernetes", "Kubernetes"), ("k8s", "Kubernetes"),
        ("aws", "AWS"), ("azure", "Azure"), ("gcp", "GCP"), ("cloud", "Cloud Architecture"),
        ("sql", "SQL"), ("postgres", "PostgreSQL"), ("mysql", "MySQL"), ("mongodb", "MongoDB"), ("redis", "Redis"),
        ("rest", "REST APIs"), ("graphql", "GraphQL"), ("api", "APIs"),
        ("ci/cd", "CI/CD"), ("git", "Git"), ("linux", "Linux"),
        ("machine learning", "Machine Learning"), ("ai", "Artificial Intelligence"),
        ("microservices", "Microservices"), ("distributed systems", "Distributed Systems"),
        ("qa", "QA Automation"), ("testing", "Testing"), ("selenium", "Selenium"), ("cypress", "Cypress"),
    ]
    found = []
    for pattern, name in common_skills:
        if re.search(r'\b' + re.escape(pattern) + r'\b', text):
            if name not in found:
                found.append(name)
        if len(found) >= 6:
            break
            
    if not found:
        t_low = title.lower()
        if "backend" in t_low:
            found = ["Backend Development", "APIs", "SQL", "Git"]
        elif "frontend" in t_low:
            found = ["Frontend Development", "JavaScript", "UI/UX", "Git"]
        elif "full" in t_low:
            found = ["Full Stack", "JavaScript", "APIs", "Git"]
        elif "devops" in t_low or "cloud" in t_low or "platform" in t_low or "infra" in t_low:
            found = ["DevOps", "Cloud Architecture", "CI/CD", "Linux"]
        elif "data" in t_low or "ml" in t_low or "ai" in t_low:
            found = ["Data Engineering", "Python", "SQL", "Analytics"]
        elif "qa" in t_low or "test" in t_low:
            found = ["QA Testing", "Test Automation", "Debugging"]
        elif "security" in t_low:
            found = ["Security Engineering", "SIEM", "OAuth", "Network Security"]
        else:
            found = ["Software Engineering", "REST APIs", "Git", "System Design"]
            
    return found


async def extract_job_metadata(
    job_description: str,
    job_title: str = "",
    location: str = ""
) -> dict:
    """
    Extract structured intelligence from a job posting using AI.
    Extracts: skills, min_yoe, max_yoe, salary, workplace_type, role_category, role_summary, is_fresher_friendly.
    """
    import time
    global _key_cooldowns

    system_prompt = """You are an expert technical recruiter and talent intelligence specialist.
Your task is to analyze a job posting (Title, Location, and Description) and extract structured metadata to match candidates accurately and explain unfamiliar corporate roles to junior developers.

Extract the following fields and output ONLY valid JSON matching this schema:
{
  "skills": ["Java", "REST APIs", "SQL"],
  "min_yoe": 0,
  "max_yoe": 2,
  "salary": "Not disclosed",
  "workplace_type": "On-site",
  "role_category": "Backend & API Development",
  "role_summary": "Backend and API integration development",
  "is_fresher_friendly": true
}

Field Rules:
1. "skills": List of 4 to 8 primary technical skills, tools, programming languages, databases, or frameworks explicitly required (e.g. Python, Docker, React, AWS, PostgreSQL). Prioritize concrete technologies over vague buzzwords. NEVER return an empty list: if specific tools are not explicitly listed in the text, extract the core technical and engineering domain skills from the responsibilities and title (e.g. "REST APIs", "SQL", "Cloud Architecture", "System Design", "Git").
2. "min_yoe": Integer. Absolute minimum years of professional experience required. If entry-level/fresher/grad/0 years/not stated, return 0. If "1-3 years", return 1. If "5+ years", return 5.
3. "max_yoe": Integer or null. Upper bound of experience if given (e.g. 2 for "0-2 years", 3 for "1-3 years"). If open-ended like "3+ years" or not specified, return null.
4. "salary": String. Disclosed compensation/salary range (e.g. "$120,000 - $140,000", "₹12 - ₹18 LPA"). If none disclosed, return "Not disclosed".
5. "workplace_type": String. Exactly one of: "Remote", "On-site", "Hybrid". Check title, location, and description.
6. "role_category": String. Choose the single best fit from:
   - "Backend & API Development"
   - "Frontend Development"
   - "Fullstack Development"
   - "DevOps & Cloud"
   - "Data / AI / ML"
   - "Mobile Development"
   - "QA & Automation"
   - "Software Engineering"
7. "role_summary": String. A 1-sentence plain-English translation (under 12 words) of what this role does (e.g. "Backend and API development for cloud services").
8. "is_fresher_friendly": Boolean. True if suitable for 0-2 YOE or fresh grads; False if strictly senior (3+ YOE).

Do NOT include markdown formatting or backticks, just the raw JSON.
"""

    # Do not truncate the JD — pass the full text so no requirements or qualifications are missed
    user_message = (
        f"Job Title: {job_title or 'Untitled'}\n"
        f"Location: {location or 'Not specified'}\n"
        f"Job Description:\n{job_description.strip()}\n\n"
        "Return JSON now:"
    )

    keys = [k.strip() for k in settings.NVIDIA_API_KEY_8B.split(",") if k.strip()]
    max_attempts = max(40, len(keys) * 3)

    for attempt in range(max_attempts):
        # Always get an available client — if all live keys are on cooldown, waits automatically!
        try:
            client, model = await _get_available_client(LLMMode.FAST, timeout=45.0)
        except RuntimeError as e:
            logger.error(f"Aborting job metadata extraction: {e}")
            break
        try:
            response = await client.chat.completions.create(
                model=model,
                messages=[
                    {"role": "system", "content": system_prompt},
                    {"role": "user", "content": user_message},
                ],
                temperature=0.0,
                max_tokens=1500,
            )
            result = response.choices[0].message.content.strip()
            data = _parse_job_metadata_json(result)
            
            # Normalize skills
            skills = data.get("skills", [])
            if not isinstance(skills, list):
                skills = []
            skills = [str(s).strip() for s in skills if str(s).strip()]
            
            # Ensure skills is never empty
            if not skills:
                skills = _infer_fallback_skills(job_title, job_description)
            
            # Normalize min_yoe
            try:
                min_yoe = int(data.get("min_yoe", 0))
            except (ValueError, TypeError):
                min_yoe = 0

            # Normalize max_yoe
            max_yoe = None
            if data.get("max_yoe") is not None:
                try:
                    max_yoe = int(data.get("max_yoe"))
                except (ValueError, TypeError):
                    max_yoe = None

            # Normalize salary
            salary = str(data.get("salary") or "Not disclosed").strip()
            if salary.lower() in ("null", "none", "n/a", "not specified", ""):
                salary = "Not disclosed"

            # Normalize workplace_type
            raw_wpt = str(data.get("workplace_type") or "").strip().lower()
            loc_lower = (location or "").lower()
            title_lower = (job_title or "").lower()
            if "remote" in raw_wpt or "remote" in loc_lower or "remote" in title_lower:
                workplace_type = "Remote"
            elif "hybrid" in raw_wpt or "hybrid" in loc_lower:
                workplace_type = "Hybrid"
            elif "site" in raw_wpt or "office" in raw_wpt:
                workplace_type = "On-site"
            else:
                workplace_type = "On-site"

            # Normalize category
            raw_cat = str(data.get("role_category") or "").strip()
            role_category = raw_cat if raw_cat else "Software Engineering"

            role_summary = str(data.get("role_summary") or "").strip()
            is_fresher_friendly = bool(data.get("is_fresher_friendly", min_yoe <= 2))
                
            return {
                "skills": skills,
                "min_yoe": min_yoe,
                "max_yoe": max_yoe,
                "salary": salary,
                "workplace_type": workplace_type,
                "role_category": role_category,
                "role_summary": role_summary,
                "is_fresher_friendly": is_fresher_friendly,
            }
        except Exception as e:
            kind = _handle_llm_key_error(client, e)
            if kind in ("rate_limit", "dead_key"):
                continue

            logger.warning(f"Failed to extract job metadata (attempt {attempt + 1}): {e}")

    # Fallback if every attempt failed (total network outage, etc.)
    fallback_skills = _infer_fallback_skills(job_title, job_description)
    loc_lower = (location or "").lower()
    return {
        "skills": fallback_skills,
        "min_yoe": 0,
        "max_yoe": None,
        "salary": "Not disclosed",
        "workplace_type": "Remote" if "remote" in loc_lower else "On-site",
        "role_category": "Software Engineering",
        "role_summary": "",
        "is_fresher_friendly": True,
    }

