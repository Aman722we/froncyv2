"""
Role configuration — maps user-selected roles to matching job title/skill keywords.
This is the single source of truth for role-based filtering across the whole app.
"""

import json
import re
from functools import lru_cache
from pathlib import Path
from loguru import logger

_ROLE_RULES_PATH = Path(__file__).resolve().parent / "role_rules.json"


def _read_and_validate_role_rules(target: Path) -> dict:
    """Read and strictly validate role_rules.json; raises on malformed config."""
    with target.open("r", encoding="utf-8") as f:
        data = json.load(f)

    if not isinstance(data, dict):
        raise ValueError(f"role_rules.json must be a JSON object: {target}")

    version = data.get("version")
    if not isinstance(version, str) or not version.strip():
        raise ValueError("role_rules.json missing valid non-empty 'version'")

    qa_stream = data.get("qa_stream")
    if not isinstance(qa_stream, dict):
        raise ValueError("role_rules.json missing 'qa_stream' object")
    for subk in ("titles", "core_skills", "neutral_skills"):
        val = qa_stream.get(subk)
        if not isinstance(val, list) or not all(isinstance(x, str) and x.strip() for x in val):
            raise ValueError(f"role_rules.json qa_stream.{subk} must be a list of non-empty strings")
    if not qa_stream["titles"]:
        raise ValueError("role_rules.json qa_stream.titles cannot be empty")

    for key in (
        "dev_title_allowlist",
        "engineering_word_blocklist",
        "ignore_title_contexts",
        "single_stack_title_markers",
        "single_stack_fullstack_overrides",
    ):
        val = data.get(key)
        if not isinstance(val, list) or not all(isinstance(x, str) and x.strip() for x in val):
            raise ValueError(f"role_rules.json '{key}' must be a list of non-empty strings")
    if not data["dev_title_allowlist"]:
        raise ValueError("role_rules.json 'dev_title_allowlist' cannot be empty")

    trt = data.get("title_required_tech")
    if not isinstance(trt, dict) or not trt:
        raise ValueError("role_rules.json 'title_required_tech' must be a non-empty object")
    for tech, equivs in trt.items():
        if not isinstance(tech, str) or not tech.strip():
            raise ValueError("role_rules.json title_required_tech keys must be non-empty strings")
        if not isinstance(equivs, list) or not equivs or not all(isinstance(x, str) and x.strip() for x in equivs):
            raise ValueError(f"role_rules.json title_required_tech[{tech!r}] must be a non-empty list of strings")

    logger.info(f"[RoleRules] Loaded role_rules.json v{version.strip()}")
    return data


@lru_cache(maxsize=1)
def _load_default_role_rules() -> dict:
    return _read_and_validate_role_rules(_ROLE_RULES_PATH)


def load_role_rules(path: str | Path | None = None) -> dict:
    """Load and validate role classification rules; validates eagerly on startup."""
    if path is None:
        return _load_default_role_rules()
    return _read_and_validate_role_rules(Path(path))


_ROLE_RULES = load_role_rules()

# All supported roles a user can pick during onboarding
ACTIVE_ROLES = [
    "frontend", "backend", "fullstack", "devops", "mobile", "data", "other"
]

ACTIVE_EXPERIENCE = ["0", "1", "2", "3-5", "5+"]

# ── Unified Stream Taxonomy (RFC-010 Specification) ───────────────────────────
STREAM_TAXONOMY = {
    "frontend": {
        "titles": [
            "frontend", "front-end", "front end", "ui developer", "ui engineer",
            "web developer", "react developer", "angular developer", "vue developer",
        ],
        "core_skills": [
            "react", "vue", "angular", "next.js", "nextjs", "svelte", "html", "css",
            "tailwind", "redux", "vite",
        ],
        "neutral_skills": ["typescript", "javascript"],
    },
    "backend": {
        "titles": [
            "backend", "back-end", "back end", "server-side", "api developer",
            "java developer", "python developer", "golang developer", "node developer",
            "ruby developer", "php developer", "c++ developer", ".net developer",
        ],
        "core_skills": [
            "node.js", "express", "django", "fastapi", "spring boot", "golang", "rust",
            "postgresql", "mysql", "mongodb", "redis", "microservices", "c++", ".net",
            "c#", "graphql", "kafka",
        ],
        "neutral_skills": ["python", "java", "sql", "rest apis", "docker"],
    },
    "fullstack": {
        "titles": [
            "fullstack", "full-stack", "full stack", "mern",
        ],
        "core_skills": [
            "react", "node.js", "next.js", "django", "fastapi", "spring boot", "express",
        ],
        "neutral_skills": ["typescript", "javascript", "python", "sql", "rest apis", "docker"],
    },
    "data_ml": {
        "titles": [
            "data scientist", "machine learning", "ml engineer", "ai engineer",
            "ai/ml", "deep learning", "nlp engineer", "computer vision",
            "llm engineer", "genai engineer", "ai researcher", "applied scientist",
        ],
        "core_skills": [
            "machine learning", "deep learning", "nlp", "computer vision",
            "pytorch", "tensorflow", "scikit-learn", "langchain", "langgraph",
            "rag", "llms", "hugging face", "transformers", "keras",
        ],
        "neutral_skills": ["python", "pandas", "numpy", "sql"],
    },
    "data_eng": {
        "titles": [
            "data engineer", "analytics engineer", "etl developer",
            "data warehouse engineer", "big data engineer", "bi engineer",
            "database administrator", "dba",
        ],
        "core_skills": [
            "spark", "hadoop", "airflow", "kafka", "dbt", "snowflake",
            "databricks", "bigquery", "data pipelines", "data warehousing",
            "redshift", "power bi", "tableau",
        ],
        "neutral_skills": ["sql", "python", "pandas"],
    },
    "devops": {
        "titles": [
            "devops", "dev ops", "sre", "site reliability", "cloud engineer",
            "platform engineer", "infrastructure engineer", "systems engineer",
        ],
        "core_skills": [
            "docker", "kubernetes", "k8s", "terraform", "ansible", "aws", "azure",
            "gcp", "ci/cd", "jenkins", "linux", "helm", "prometheus", "grafana",
        ],
        "neutral_skills": ["bash", "git", "python"],
    },
    "mobile": {
        "titles": [
            "mobile developer", "mobile engineer", "android developer", "ios developer",
            "flutter developer", "react native developer", "mobile app developer",
        ],
        "core_skills": [
            "android", "ios", "react native", "flutter", "kotlin", "swift",
            "jetpack compose", "swiftui",
        ],
        "neutral_skills": [],
    },
    "qa": {
        "titles": list(_ROLE_RULES["qa_stream"]["titles"]),
        "core_skills": list(_ROLE_RULES["qa_stream"]["core_skills"]),
        "neutral_skills": list(_ROLE_RULES["qa_stream"]["neutral_skills"]),
    },
    "other": {
        "titles": [],
        "core_skills": [],
        "neutral_skills": [],
    }
}

@lru_cache(maxsize=2048)
def compile_token_pattern(token: str) -> re.Pattern:
    """
    Compiles token with strict word-boundary or lookaround regex.
    Tokens containing non-alphanumeric punctuation (e.g. c++, .net, ci/cd, ai/ml, server-side)
    use non-word character lookarounds so symbols are preserved cleanly.
    """
    t = token.strip().lower()
    if re.search(r"[^a-z0-9\s]", t):
        return re.compile(rf"(?<![\w]){re.escape(t)}(?![\w])", re.IGNORECASE)
    else:
        return re.compile(rf"\b{re.escape(t)}\b", re.IGNORECASE)

GENERIC_TITLE_WORDS = {"developer", "engineer", "specialist", "programmer", "architect", "lead", "senior", "junior", "role", "job"}

@lru_cache(maxsize=1024)
def resolve_user_stream_cached(raw_role: str, has_ml_skills: bool = False, has_eng_skills: bool = False) -> tuple:
    """Cached stream resolver. Input raw_role must be pre-normalized."""
    r_lower = " ".join(raw_role.strip().lower().split())
    if r_lower in STREAM_TAXONOMY:
        return (r_lower, (), False)
    
    if r_lower == "data":
        if has_ml_skills:
            return ("data_ml", (), False)
        elif has_eng_skills:
            return ("data_eng", (), False)
        return ("data_ml", (), False)  # Default for data stream is AI/ML Data Science

    # Custom role handling
    words = [w for w in re.split(r"[\s/,-]+", r_lower) if w and w not in GENERIC_TITLE_WORDS]
    if not words:
        words = [r_lower]
        
    # Check affiliation based on domain keywords
    affil = "other"
    for w in words:
        if w in {"java", "python", "golang", "go", "rust", "backend", "api", "node", "django", "spring"}:
            affil = "backend"
            break
        elif w in {"react", "vue", "angular", "frontend", "ui", "web"}:
            affil = "frontend"
            break
        elif w in {"ml", "ai", "machine", "deep", "nlp", "vision", "data", "scientist"}:
            affil = "data_ml"
            break
        elif w in {"etl", "spark", "hadoop", "warehouse", "bi", "analytics"}:
            affil = "data_eng"
            break
        elif w in {"devops", "cloud", "sre", "infra", "kubernetes", "docker", "aws", "azure"}:
            affil = "devops"
            break
        elif w in {"android", "ios", "flutter", "mobile"}:
            affil = "mobile"
            break
        elif w in {"qa", "sdet", "testing", "tester", "quality", "playwright", "cypress", "selenium"}:
            affil = "qa"
            break

    return (affil, tuple(words), True)

def resolve_user_stream(role_pref: str, user_skills: list[str] = None) -> dict:
    """
    Resolves user's role preference to canonical stream and extracted keywords.
    Differentiates legacy 'data' into 'data_ml' or 'data_eng' based on user skills.
    """
    clean_role = (role_pref or "fullstack").strip()
    skills_list = [str(s) for s in (user_skills or []) if s]
    skills_set = {s.lower().strip() for s in skills_list}
    has_ml = bool(skills_set & set(STREAM_TAXONOMY["data_ml"]["core_skills"]))
    has_eng = bool(skills_set & set(STREAM_TAXONOMY["data_eng"]["core_skills"]))
    stream, words, is_custom = resolve_user_stream_cached(clean_role, has_ml, has_eng)
    return {
        "stream": stream,
        "custom_keywords": list(words),
        "is_custom": is_custom,
        "skills": skills_list,
    }

def _strip_ignored_title_contexts(title: str, rules: dict | None = None) -> str:
    """Strip benign context phrases (e.g. 'SAP Labs', 'Cisco IOS') before tech-token matching."""
    if not title:
        return ""
    r = rules or _ROLE_RULES
    cleaned = title.lower()
    for ctx in r["ignore_title_contexts"]:
        cleaned = compile_token_pattern(ctx).sub(" ", cleaned)
    return " ".join(cleaned.split())


def get_missing_title_tech(user_skills: list[str] | tuple[str, ...] | None, title: str | None) -> list[str]:
    """Return list of primary title tech markers missing from user's skills."""
    clean_title = _strip_ignored_title_contexts(title or "")
    if not clean_title:
        return []

    try:
        from utils.messages import SKILL_SYNONYMS
    except Exception:
        SKILL_SYNONYMS = {}

    user_raw: list[str] = []
    user_norm_set: set[str] = set()
    for s in (user_skills or []):
        sl = str(s).strip().lower()
        if not sl:
            continue
        user_raw.append(sl)
        user_norm_set.add(sl)
        if sl in SKILL_SYNONYMS:
            user_norm_set.add(SKILL_SYNONYMS[sl])

    missing: list[str] = []
    for marker, equivs in _ROLE_RULES["title_required_tech"].items():
        if not compile_token_pattern(marker).search(clean_title):
            continue
        matched = False
        for eq in equivs:
            eq_l = eq.lower().strip()
            eq_norm = SKILL_SYNONYMS.get(eq_l, eq_l)
            if eq_l in user_norm_set or eq_norm in user_norm_set:
                matched = True
                break
            pat = compile_token_pattern(eq_l)
            if any(pat.search(us) for us in user_raw):
                matched = True
                break
        if not matched:
            missing.append(marker)
    return missing


def _user_matches_stream_job_skill(
    user_skills: list[str] | tuple[str, ...],
    job: dict,
    target_streams: set[str],
) -> bool:
    """Return True if user shares >= 1 domain skill with the job or target backend/frontend stream."""
    if not user_skills or not target_streams:
        return False
    try:
        from utils.messages import SKILL_SYNONYMS
    except Exception:
        SKILL_SYNONYMS = {}

    allowed_tokens: set[str] = set()
    for s in target_streams:
        tax = STREAM_TAXONOMY.get(s, {})
        allowed_tokens.update(tax.get("core_skills", []))
        if s == "backend":
            allowed_tokens.update({"python", "java", "sql", "rest apis", "php", "ruby", "laravel"})
        elif s == "frontend":
            allowed_tokens.update({"javascript", "typescript"})

    job_skills = [str(sk).lower().strip() for sk in (job.get("skills") or []) if sk]
    job_skills_norm = [SKILL_SYNONYMS.get(js, js) for js in job_skills]
    job_desc = (job.get("description") or "").lower()

    user_tokens: list[str] = []
    for us in user_skills:
        u = str(us).lower().strip()
        if not u:
            continue
        norm = SKILL_SYNONYMS.get(u, u)
        if u in allowed_tokens or norm in allowed_tokens:
            user_tokens.append(u)
            if norm != u:
                user_tokens.append(norm)

    if not user_tokens:
        return False

    if not job_skills and not job_desc:
        return True

    for tok in user_tokens:
        pat = compile_token_pattern(tok)
        if any(pat.search(js) for js in job_skills) or any(pat.search(js) for js in job_skills_norm):
            return True
        if job_desc and pat.search(job_desc):
            return True
    return False


def classify_job_streams(title: str, role_category: str = "", skills: list[str] = None) -> set[str]:
    """
    Deterministic multi-stream job classifier based on Title and Core Skills.
    Returns the set of streams this job belongs to.
    """
    streams = set()
    t_clean = _strip_ignored_title_contexts(title or "")
    cat_clean = _strip_ignored_title_contexts(role_category or "")
    s_list = [str(s).lower().strip() for s in (skills or []) if s]

    has_single_stack_marker = any(
        compile_token_pattern(m).search(t_clean)
        for m in _ROLE_RULES["single_stack_title_markers"]
    )
    has_fullstack_override = any(
        compile_token_pattern(ov).search(t_clean)
        for ov in _ROLE_RULES["single_stack_fullstack_overrides"]
    )
    block_fullstack_promote = has_single_stack_marker and not has_fullstack_override

    for stream, tax in STREAM_TAXONOMY.items():
        if stream == "other":
            continue
        # Title & Category Check
        for pat_str in tax["titles"]:
            if compile_token_pattern(pat_str).search(t_clean) or (cat_clean and compile_token_pattern(pat_str).search(cat_clean)):
                streams.add(stream)
                break
        
        # Skill Check (if not already matched by title)
        if stream not in streams and s_list:
            if stream == "fullstack":
                # Require both frontend and backend signals so two frontend frameworks (e.g. React+Next.js)
                # or two backend frameworks (Django+FastAPI) don't self-promote to fullstack.
                has_fe_sig = any(
                    compile_token_pattern(cs).search(s)
                    for cs in ("react", "next.js")
                    for s in s_list
                )
                has_be_sig = any(
                    compile_token_pattern(cs).search(s)
                    for cs in ("node.js", "django", "fastapi", "spring boot", "express")
                    for s in s_list
                )
                if has_fe_sig and has_be_sig and not block_fullstack_promote:
                    streams.add(stream)
            else:
                core_hits = sum(1 for cs in tax["core_skills"] if any(compile_token_pattern(cs).search(s) for s in s_list))
                if core_hits >= 2:
                    streams.add(stream)
                elif stream in ("mobile", "devops") and core_hits >= 1:
                    streams.add(stream)

    if "frontend" in streams and "backend" in streams and not block_fullstack_promote:
        streams.add("fullstack")
    if "fullstack" in streams:
        streams.add("frontend")
        streams.add("backend")

    if not streams:
        streams.add("other")
    return streams

def compute_role_alignment(user_role_info: dict, job: dict) -> int:
    """
    Computes deterministic role alignment percentage (0 to 100) following RFC-010 & RFC-014:
      - Rule 0 (Dev Allowlist / Engineering-Word Blocklist): 0% for non-dev titles on dev streams
      - Rule 1 (QA Conflict & Opposing Stream Gate): 0% (or 65%/20% for fullstack -> pure backend/frontend)
      - Rule 2 (Explicit Title Match): 100%
      - Rule 3 (Multi-Stream Title Match): 95%
      - Rule 4 (Neutral Title + Core Skills): 85% (>=2 hits) / 70% (1 hit) / 40% (neutral hit)
      - Rule 5 (Fallback): 20%
    """
    user_stream = user_role_info["stream"]
    custom_keywords = user_role_info.get("custom_keywords", [])
    user_skills = user_role_info.get("skills") or []
    title_raw = job.get("title") or ""
    clean_title = _strip_ignored_title_contexts(title_raw)
    job_streams = classify_job_streams(title_raw, job.get("role_category") or "", job.get("skills") or [])

    # RFC-018: Do NOT let user_stream == 'other' bypass hard non-tech vetoes
    try:
        from config import settings
        if settings.UNIFIED_JOB_FILTER:
            from utils.job_filter import DECISION_DROP, evaluate_role_purity
            if evaluate_role_purity(title_raw).decision == DECISION_DROP:
                return 0
    except Exception:
        pass

    # Rule 0 & Rule 1: Non-Dev Allowlist/Blocklist, QA Gate, Conflicting Title Gate
    if user_stream != "other":
        # Engineering-word blocklist overrides titles containing engineering words -> 0%
        if any(compile_token_pattern(b).search(clean_title) for b in _ROLE_RULES["engineering_word_blocklist"]):
            return 0

        # Allowlist decides whether title represents an engineering/tech role
        has_dev_title = any(
            compile_token_pattern(a).search(clean_title)
            for a in _ROLE_RULES["dev_title_allowlist"]
        ) or any(
            compile_token_pattern(t).search(clean_title)
            for s, tax in STREAM_TAXONOMY.items()
            if s != "other"
            for t in tax["titles"]
        )
        if not has_dev_title:
            return 0

        # Explicit QA conflict gate: QA titles conflict with non-QA dev streams unless title names user's stream
        is_qa_title = any(
            compile_token_pattern(t).search(clean_title)
            for t in STREAM_TAXONOMY["qa"]["titles"]
        )
        if is_qa_title and user_stream != "qa":
            mentions_user_stream = any(
                compile_token_pattern(t).search(clean_title)
                for t in STREAM_TAXONOMY.get(user_stream, {}).get("titles", [])
            )
            if not mentions_user_stream:
                return 0

        compat_streams = {user_stream, "other"}
        if user_stream in ("frontend", "backend", "fullstack"):
            compat_streams.add("fullstack")
        overlap = job_streams & compat_streams
        if not overlap:
            is_explicit_conflict = any(
                compile_token_pattern(t).search(clean_title)
                for s, tax in STREAM_TAXONOMY.items()
                if s not in compat_streams
                for t in tax["titles"]
            )
            if is_explicit_conflict:
                # Non-cliff (RFC-014): fullstack user -> pure backend/frontend without missing title tech
                if user_stream == "fullstack" and job_streams <= {"backend", "frontend"}:
                    if get_missing_title_tech(user_skills, title_raw):
                        return 0
                    if _user_matches_stream_job_skill(user_skills, job, job_streams & {"backend", "frontend"}):
                        return 65
                    return 20
                return 0

    # Rule 2: Explicit Title Match (Custom or Canonical Stream)
    if user_role_info.get("is_custom") and custom_keywords:
        if all(compile_token_pattern(kw).search(clean_title) for kw in custom_keywords):
            return 100

    if user_stream in STREAM_TAXONOMY:
        for t in STREAM_TAXONOMY[user_stream]["titles"]:
            if compile_token_pattern(t).search(clean_title):
                return 100

    # Rule 3: Multi-Stream Title Match
    if len(job_streams) > 1 and (user_stream in job_streams or ("fullstack" in job_streams and user_stream in ("frontend", "backend", "fullstack"))):
        return 95

    # Rule 4: Neutral Title + Core Domain Skills
    job_skills_lower = [str(s).lower().strip() for s in (job.get("skills") or []) if s]
    job_desc_lower = (job.get("description") or "").lower()
    
    core_skills = STREAM_TAXONOMY.get(user_stream, {}).get("core_skills", [])
    core_hits = 0
    for cs in core_skills:
        pat = compile_token_pattern(cs)
        if any(pat.search(s) for s in job_skills_lower) or (job_desc_lower and pat.search(job_desc_lower)):
            core_hits += 1

    if core_hits >= 2:
        return 85
    elif core_hits == 1:
        return 70

    neutral_skills = STREAM_TAXONOMY.get(user_stream, {}).get("neutral_skills", [])
    neutral_hits = any(
        compile_token_pattern(ns).search(s)
        for ns in neutral_skills
        for s in job_skills_lower
    )
    if neutral_hits:
        return 40

    return 20

# ── Backward-Compatible Role Keywords Mapping ──────────────────────────────────
# Preserves legacy imports in handlers/admin.py, etc. Cleaned of generic noise.
ROLE_KEYWORDS: dict[str, list[str]] = {
    "frontend": STREAM_TAXONOMY["frontend"]["titles"] + STREAM_TAXONOMY["frontend"]["core_skills"],
    "backend": STREAM_TAXONOMY["backend"]["titles"] + STREAM_TAXONOMY["backend"]["core_skills"],
    "fullstack": STREAM_TAXONOMY["fullstack"]["titles"] + STREAM_TAXONOMY["fullstack"]["core_skills"],
    "devops": STREAM_TAXONOMY["devops"]["titles"] + STREAM_TAXONOMY["devops"]["core_skills"],
    "mobile": STREAM_TAXONOMY["mobile"]["titles"] + STREAM_TAXONOMY["mobile"]["core_skills"],
    "qa": STREAM_TAXONOMY["qa"]["titles"] + STREAM_TAXONOMY["qa"]["core_skills"],
    "data": (
        STREAM_TAXONOMY["data_ml"]["titles"] + STREAM_TAXONOMY["data_ml"]["core_skills"] +
        STREAM_TAXONOMY["data_eng"]["titles"] + STREAM_TAXONOMY["data_eng"]["core_skills"]
    ),
    "other": [],
}

FRONTEND_SKILLS = ROLE_KEYWORDS["frontend"]
