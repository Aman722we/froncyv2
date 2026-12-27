"""
Message templates for FroncyBot — MarkdownV2 formatted.
All bot-facing text lives here to keep handlers clean.
"""
from utils.helpers import escape_md


# ──────────────────────────────────────────────
# Onboarding
# ──────────────────────────────────────────────

ONBOARDING_STEPS = 2

def _step_bar(current: int) -> str:
    """Generate a visual progress bar for onboarding. current is 1-indexed."""
    filled = "🟢"
    empty  = "⚪"
    bar = "".join(filled if i < current else empty for i in range(ONBOARDING_STEPS))
    return f"\\[{bar}\\] Step {escape_md(str(current))} of {ONBOARDING_STEPS}"

def welcome_message(first_name: str = "there", bot_name: str = "Froncy") -> str:
    safe_name = escape_md(first_name)
    return (
        f"👋 Hey {safe_name}\\!\n\n"
        "Struggling to land your first frontend job?\n\n"
        f"{escape_md(bot_name)} curates the best frontend jobs & internships for freshers, "
        "delivers instant alerts directly from company career pages, and tracks "
        "every application so nothing falls through the cracks\\.\n\n"
        "*7 days free\\. No card needed\\. Cancel anytime\\.* \n\n"
        "Let's get you interviews, not just applications\\. 🎯\n\n"
        "What best describes you?"
    )


def skills_prompt(first_name: str = None) -> str:
    from config import settings
    bar = _step_bar(1)
    greeting = f"👋 Hey {escape_md(first_name)}\\! " if first_name else ""
    dev_badge = f"🧪 *\\[DEV MODE\\]* 🧪\n\n" if settings.ENVIRONMENT != "production" else ""
    return (
        f"{dev_badge}"
        f"{bar}\n\n"
        f"{greeting}*Pick your frontend skills* 🛠️\n"
        "\\(Select all that apply, then tap *Next*\\)"
    )


def trial_activated_message(trial_expires_at, bot_name: str = "us") -> str:
    """Shown after onboarding completes."""
    if trial_expires_at:
        try:
            hour_12 = trial_expires_at.hour % 12 or 12
            formatted_date = (
                trial_expires_at.strftime("%A, %B ")
                + str(trial_expires_at.day)
                + f" at {hour_12}:{trial_expires_at.minute:02d} "
                + trial_expires_at.strftime("%p UTC")
            )
            expires_str = escape_md(formatted_date)
        except Exception:
            expires_str = escape_md(trial_expires_at.strftime("%A, %B %d at %I:%M %p UTC"))
    else:
        expires_str = "7 days from now"
    return (
        "\U0001F680 *7\\-Day Pro Trial: Activated\\!*\n\n"
        "For the next 7 days, you have full Pro trial access:\n\n"
        "\u26A1 *Instant job alerts*\n"
        "Get notified the moment a relevant job appears directly on company career pages\\.\n\n"
        "\U0001F3AF *Full Job Match Scores*\n"
        "See exactly how well each opportunity matches your skills and profile\\.\n\n"
        "\U0001F3E2 *Fresh, direct\\-source jobs*\n"
        "Discover jobs directly from company career pages before they spread to saturated job boards\\.\n\n"
        "\U0001F4EC *Curated Daily Feed*\n"
        "Get your top 8 matched jobs delivered right to your chat every day\\.\n\n"
        "No card needed\\. No auto\\-charge\\. Ever\\.\n\n"
        "After 7 days, choose whether to upgrade to Pro or stay on Free\\.\n"
        "Either way, your data stays\\.\n\n"
        f"Your trial expires: {expires_str}\n\n"
        "*What would you like to do first?*"
    )


def onboarding_complete(skills: list[str], location: str, has_resume: bool) -> str:
    """Legacy fallback — now replaced by trial_activated_message in most flows."""
    skills_text = escape_md(", ".join(skills)) if skills else "None selected"
    loc_map = {"remote": "🌏 Remote", "india": "🇮🇳 India", "both": "🌐 Both"}
    loc_text = loc_map.get(location, location)
    resume_text = "✅ Uploaded" if has_resume else "❌ Not uploaded yet"

    return (
        "✅ *You're all set\\!*\n\n"
        f"*Skills:* {skills_text}\n"
        f"*Location:* {escape_md(loc_text)}\n"
        f"*Resume:* {resume_text}\n\n"
        "I'll send your first job alerts tomorrow morning\\.\n\n"
        "What would you like to do now?"
    )


def onboarding_preview_message(
    jobs: list[dict],
    header_mode: str,
    tracked_count: int | None = None,
    now_utc=None,
    **kwargs,
) -> str:
    """Message 1 of post-onboarding completion: profile saved + up to 3 spaced career-page matches."""
    from utils.helpers import format_job_freshness, format_tracked_companies_count

    count_str = format_tracked_companies_count(tracked_count)
    parts = ["🎉 *Profile setup complete\\!*"]

    if jobs:
        header = (
            "⚡ *Live Openings Matching Your Profile*"
            if header_mode == "live"
            else "📋 *Recent Openings Matching Your Profile*"
        )
        parts.append(header)
        for idx, job in enumerate(jobs[:3], 1):
            title = escape_md((job.get("title") or "Role").strip() or "Role")
            company = escape_md((job.get("company") or "Company").strip() or "Company")

            raw_loc = (job.get("location") or "").strip()
            wp = (job.get("workplace_type") or "").strip().title()
            if wp.lower() in ("on-site", "onsite", "in-office"):
                wp = "On-site"
            elif wp.lower() in ("remote", "wfh"):
                wp = "Remote"
            elif wp.lower() == "hybrid":
                wp = "Hybrid"

            if not raw_loc:
                loc_disp = "Remote" if wp == "Remote" else (f"Global ({wp})" if wp else "India")
            elif wp and wp.lower() not in raw_loc.lower():
                loc_disp = f"{raw_loc} ({wp})"
            else:
                loc_disp = raw_loc

            freshness = format_job_freshness(
                job.get("posted_at"),
                first_seen_at=job.get("first_seen_at"),
                precision=job.get("posted_at_precision"),
                source_provider=job.get("source_provider"),
                now_utc=now_utc,
                short=True,
            )
            score = int(job.get("_preview_score", 0) or 0)
            parts.append(
                f"{idx}\\. *{title}* @ *{company}*\n"
                f"   📍 {escape_md(loc_disp)} • 🎯 *{score}%* • 🕒 _{escape_md(freshness)}_"
            )
        parts.append("_Tap a job below for details \\& apply link\\._")
    else:
        parts.append(
            f"We're monitoring {escape_md(count_str)} company career pages for your profile\\. "
            "No recent high\\-fit matches landed in the last 7 days — check Daily Feed anytime\\!"
        )

    return "\n\n".join(parts)


def onboarding_plan_status_message(
    plan: str = "free",
    pricing: dict | None = None,
    trial_expires_at=None,
    notify_instant_alerts: bool = True,
    tracked_count: int | None = None,
    bot_name: str = "Froncy",
) -> str:
    """Message 2 of post-onboarding completion: active plan status and Pro alert summary."""
    from config import settings
    from utils.helpers import is_paid_plan, format_tracked_companies_count

    count_str = format_tracked_companies_count(tracked_count)
    portal_phrase = f"{escape_md(count_str)} company career portals we monitor"

    if is_paid_plan(plan):
        return (
            "💎 *Pro Plan Active*\n\n"
            f"⚡ {escape_md(bot_name)} alerts you on Telegram as matching roles are detected\\."
        )

    if plan == "trial":
        exp_str = "7 days"
        if trial_expires_at:
            try:
                exp_str = trial_expires_at.strftime("%b %d")
            except Exception:
                pass
        if notify_instant_alerts:
            return (
                f"🚀 *Pro Trial Active* \\(until {escape_md(exp_str)}\\)\n\n"
                "⚡ Automated alerts are enabled as matching roles are detected\\."
            )
        return (
            f"🚀 *Pro Trial Active* \\(until {escape_md(exp_str)}\\)\n\n"
            "⏸ Automated alerts are currently paused in Notification Settings\\."
        )

    price_val = (pricing or {}).get("current_price")
    if getattr(settings, "UPGRADE_COPY_V2", True):
        if price_val:
            daily_val = round(float(price_val) / 30.0, 1)
            price_phrase = escape_md(f"₹{int(price_val)}/month (~₹{daily_val}/day)")
            billing_line = f"*{price_phrase}* — renews monthly · Cancel anytime in Settings\\."
        else:
            billing_line = "Renews monthly · Cancel anytime in Settings\\."
        if getattr(settings, "FREE_INSTANT_ALERTS_ENABLED", False):
            from services.free_alert_service import format_free_preview_status
            fp_limit = int(getattr(settings, "FREE_INSTANT_ALERTS_LIMIT", 5))
            fp_min = int(getattr(settings, "FREE_INSTANT_ALERTS_MIN_SCORE", 65))
            fp_line = escape_md(format_free_preview_status(0, fp_limit, fp_min))
            return (
                "🆓 *Free Plan Active* \\(Daily 9 AM Digest\\)\n\n"
                f"_{fp_line}_\n\n"
                f"⚡ *Pro* checks {portal_phrase} regularly and alerts you as matching roles are detected\\.\n"
                f"{billing_line}"
            )
        return (
            "🆓 *Free Plan Active* \\(Daily 9 AM Digest\\)\n\n"
            f"⚡ *Pro* checks {portal_phrase} regularly and alerts you as matching roles are detected\\.\n"
            f"{billing_line}"
        )

    price_tag = f" \\({escape_md(f'₹{price_val}/mo')}\\)" if price_val else ""
    return (
        "🆓 *Free Plan Active* \\(Daily Curated Feed\\)\n\n"
        f"⚡ *Pro{price_tag}* monitors {escape_md(count_str)} career pages & sends alerts as matching roles are detected\\."
    )


# ──────────────────────────────────────────────
# Main Menu
# ──────────────────────────────────────────────

def main_menu(user: dict | None = None, pricing: dict | None = None, bot_name: str = "Froncy") -> str:
    user = user or {}
    from utils.helpers import get_effective_plan
    plan = get_effective_plan(user)

    if plan in ("pro", "proplus", "premium"):
        expires_at = user.get("plan_expires_at")
        date_str = f"{expires_at.day} {expires_at.strftime('%b')}" if expires_at else "soon"
        early_tag = " \\(Early Adopter 🚀\\)" if user.get("is_early_adopter") else ""
        return (
            f"🏠 *{escape_md(bot_name)}*\n"
            rf"Plan: 💎 Pro{early_tag} \(unlimited jobs • Instant Alerts • Renews: {escape_md(date_str)}\)"
        )

    is_trial = user.get("is_trial", False) or plan == "trial"
    
    if is_trial:
        trial_expires = user.get("trial_expires_at")
        from datetime import datetime, timezone
        if trial_expires:
            if hasattr(trial_expires, "tzinfo") and trial_expires.tzinfo is None:
                trial_expires = trial_expires.replace(tzinfo=timezone.utc)
            remaining = trial_expires - datetime.now(timezone.utc)
            hours_left = max(0, int(remaining.total_seconds() / 3600))
            if hours_left > 0:
                time_str = f"{hours_left}h remaining"
                return (
                    f"🏠 *{escape_md(bot_name)}*\n"
                    rf"Plan: ⭐️ Pro Trial \(unlimited jobs • Instant Alerts • {escape_md(time_str)}\)"
                )
            # If hours_left <= 0, fall through to free plan
        else:
            return (
                f"🏠 *{escape_md(bot_name)}*\n"
                rf"Plan: ⭐️ Pro Trial \(unlimited jobs • Instant Alerts • active\)"
            )

    # Free plan
    return (
        f"🏠 *{escape_md(bot_name)}*\n"
        r"Plan: Free \(limited jobs • no instant alerts\)"
    )

def compute_match_details(user_skills: list[str], job_skills: list[str], user_exp: str = "0", job_exp: int | None = None) -> dict:
    """Compute a weighted match score: 70% skills + 30% experience."""
    
    # ── Skills Component (70% weight) ──
    if not job_skills:
        skill_pct = 50  # unknown job requirements = neutral
        matched_disp, missing_disp = [], []
    else:
        user_set = set()
        for s in user_skills:
            s_clean = str(s).lower().strip()
            if s_clean:
                user_set.add(s_clean)
                norm = SKILL_SYNONYMS.get(s_clean)
                if norm:
                    user_set.add(norm)

        matched_disp, missing_disp = [], []
        matched_count = 0
        
        for raw_jskill in job_skills:
            if _matches_skill(user_set, raw_jskill):
                matched_count += 1
                matched_disp.append(raw_jskill)
            else:
                missing_disp.append(raw_jskill)
                    
        skill_pct = int((matched_count / len(job_skills)) * 100) if job_skills else 50
    
    # ── Experience Component (30% weight) ──
    u_map = {"0": 0, "1": 1, "2": 2, "3_5": 4, "5_plus": 6, "5+": 6}
    user_exp_str = str(user_exp).strip()
    if user_exp_str.isdigit():
        u_exp_years = int(user_exp_str)
    else:
        u_exp_years = u_map.get(user_exp_str, 0)
    
    exp_pct = 50  # default: unknown job requirement
    exp_note = None
    
    if job_exp is not None and job_exp > 0:
        gap = u_exp_years - job_exp
        if gap >= 0:
            exp_pct = 100  # meets or exceeds
            if gap > 2:
                exp_note = f"✅ You exceed the {job_exp}+ yr requirement"
            else:
                exp_note = f"✅ You meet the {job_exp}+ yr requirement"
        elif gap == -1:
            exp_pct = 60  # close
            exp_note = f"⚠️ Requires {job_exp}+ yrs (you have {u_exp_years})"
        else:
            exp_pct = max(0, 100 + (gap * 25))  # steep penalty
            exp_note = f"🔴 Requires {job_exp}+ yrs (you have {u_exp_years})"
    
    # ── Weighted Total ──
    total_score = int(skill_pct * 0.70 + exp_pct * 0.30)
    
    # Severe penalty for massive experience gaps (hard filters)
    if job_exp is not None and job_exp > 0:
        gap = u_exp_years - job_exp
        if gap < -7:
            # Huge gap (e.g. 0-1 yr applying for 10+ yrs)
            total_score = int(total_score * 0.20)
        elif gap <= -5:
            # Major gap (e.g. fresher applying for Senior 5-8+ role)
            total_score = int(total_score * 0.35)
        elif gap <= -3:
            # Significant gap
            total_score = int(total_score * 0.60)
        elif gap == -2:
            # Small gap, minor penalty
            total_score = int(total_score * 0.85)

    total_score = max(0, min(100, total_score))
    
    return {
        "score": total_score,
        "skill_pct": skill_pct,
        "exp_pct": exp_pct,
        "matched": matched_disp,
        "missing": missing_disp,
        "exp_note": exp_note,
        "job_exp": job_exp,
    }

# ─────────────────────────────────────────────────────────────────────────────
# Intelligent Skill Concept Mapping & Synonym Normalization
# ─────────────────────────────────────────────────────────────────────────────

SKILL_SYNONYMS: dict[str, str] = {
    "k8s": "kubernetes",
    "golang": "go",
    "postgres": "postgresql",
    "postgresql": "postgres",
    "nextjs": "next.js",
    "reactjs": "react",
    "nodejs": "node.js",
    "node": "node.js",
    "ts": "typescript",
    "js": "javascript",
    "py": "python",
    "cicd": "ci/cd",
    "ci / cd": "ci/cd",
    "amazon web services": "aws",
    "google cloud": "gcp",
    "google cloud platform": "gcp",
    "tf": "terraform",
    "mongo": "mongodb",
    "restful": "rest apis",
    "rest": "rest apis",
    "rest api": "rest apis",
    "rest apis": "rest apis",
    "restful api": "rest apis",
    "restful apis": "rest apis",
    "api": "rest apis",
    "apis": "rest apis",
    "api integration": "rest apis",
    "api integrations": "rest apis",
    "api design": "rest apis",
    "api development": "rest apis",
    "api testing": "rest apis",
    "llms": "llm",
    "llm": "llm",
    "fast-api": "fastapi",
    "spring": "spring boot",
    "springboot": "spring boot",
    "expressjs": "express",
    "express.js": "express",
    "vuejs": "vue",
    "vue.js": "vue",
    "angularjs": "angular",
    "tailwindcss": "tailwind",
    "tailwind css": "tailwind",
    "gql": "graphql",
}

TECH_CONCEPT_MAP: dict[str, list[str]] = {
    # Container & Cloud Infrastructure
    "container orchestration": ["docker", "kubernetes", "k8s", "helm", "ecs", "eks", "openshift", "podman", "containerd", "containers"],
    "containers": ["docker", "kubernetes", "k8s", "containerd", "podman"],
    "containerization": ["docker", "kubernetes", "k8s", "containerd", "podman"],
    "distributed systems": ["microservices", "kafka", "grpc", "rabbitmq", "redis", "consul", "service mesh", "envoy", "pub/sub", "distributed", "event-driven", "zeromq"],
    "microservices": ["microservice", "docker", "kubernetes", "grpc", "kafka", "rest apis", "fastapi", "spring boot", "go", "golang"],
    "cloud-native": ["kubernetes", "k8s", "docker", "aws", "gcp", "azure", "serverless", "cloud", "microservices"],
    "cloud-native architecture": ["kubernetes", "k8s", "docker", "aws", "gcp", "azure", "serverless", "cloud", "microservices"],
    "cloud": ["aws", "azure", "gcp", "google cloud", "amazon web services", "digitalocean", "serverless", "lambda", "s3", "ec2"],
    "infrastructure as code": ["terraform", "pulumi", "cloudformation", "cdk", "ansible", "chef", "puppet", "iac"],
    "iac": ["terraform", "pulumi", "cloudformation", "cdk", "ansible"],
    "ci/cd": ["git", "github actions", "jenkins", "gitlab ci", "circleci", "argo cd", "argocd", "travis", "bitbucket pipelines", "cicd"],
    "devops": ["docker", "kubernetes", "k8s", "aws", "terraform", "ci/cd", "jenkins", "github actions", "ansible", "linux"],
    
    # AI / ML & GenAI
    "genai": ["llm", "langchain", "rag", "llamaindex", "huggingface", "prompt engineering", "openai", "anthropic", "dspy", "fine-tuning", "pytorch", "chatgpt"],
    "generative ai": ["llm", "langchain", "rag", "llamaindex", "huggingface", "prompt engineering", "openai", "anthropic", "dspy", "fine-tuning", "pytorch"],
    "llm evaluation": ["prompt engineering", "llm", "genai", "langchain", "rag", "openai", "evals", "dspy"],
    "prompt automation": ["prompt engineering", "langchain", "llm", "genai", "openai", "python"],
    "multi-agent systems": ["langchain", "langgraph", "crewai", "autogen", "llm", "genai", "python"],
    "llmops": ["mlops", "langchain", "huggingface", "rag", "fine-tuning", "llm", "docker", "kubernetes"],
    "text2sql": ["sql", "llm", "langchain", "rag", "python"],
    "fine-tuning": ["pytorch", "huggingface", "transformers", "lora", "qlora", "tensorflow", "python"],
    "ai/ml": ["machine learning", "python", "pytorch", "tensorflow", "scikit-learn", "pandas", "numpy", "deep learning", "nlp"],
    "machine learning": ["python", "pytorch", "tensorflow", "scikit-learn", "pandas", "numpy", "deep learning", "nlp", "xgboost"],
    "data science": ["python", "pandas", "numpy", "scikit-learn", "sql", "r", "jupyter", "matplotlib", "seaborn", "statistics"],
    "deep learning": ["pytorch", "tensorflow", "keras", "neural networks", "cnn", "rnn", "transformers"],
    "nlp": ["natural language processing", "spacy", "nltk", "transformers", "huggingface", "bert", "llm"],

    # Big Data & Data Engineering
    "big data": ["spark", "apache spark", "pyspark", "databricks", "hadoop", "kafka", "flink", "hive"],
    "data engineering": ["sql", "python", "spark", "pyspark", "airflow", "kafka", "dbt", "snowflake", "bigquery", "etl"],
    "data pipelines": ["airflow", "kafka", "spark", "dbt", "etl", "python", "sql"],
    "etl": ["airflow", "spark", "dbt", "sql", "python", "glue"],

    # Testing & QA
    "test frameworks": ["jest", "cypress", "playwright", "selenium", "pytest", "mocha", "chai", "junit", "testng", "postman", "jmeter", "vitest", "testing"],
    "automated testing": ["jest", "cypress", "playwright", "selenium", "pytest", "junit", "postman", "qa", "automation"],
    "qa automation": ["selenium", "playwright", "cypress", "pytest", "appium", "test automation"],

    # APIs & Web Architecture
    "rest apis": ["rest", "api", "fastapi", "express", "flask", "django", "spring boot", "postman", "swagger", "openapi"],
    "api development": ["rest apis", "fastapi", "express", "graphql", "grpc", "node", "spring boot", "swagger"],
    "web development": ["html", "css", "javascript", "typescript", "react", "node", "vue", "angular"],

    # Web & Fullstack / Backend / Frontend
    "frontend": ["react", "next.js", "nextjs", "vue", "angular", "svelte", "typescript", "javascript", "html", "css", "tailwind"],
    "backend": ["node", "express", "python", "django", "fastapi", "java", "spring boot", "go", "golang", "rust", "sql", "postgresql", "mongodb"],
    "fullstack": ["react", "node", "next.js", "nextjs", "express", "mern", "mean", "typescript", "javascript", "mongodb", "postgresql", "python"],

    # Databases
    "relational databases": ["sql", "postgresql", "postgres", "mysql", "mariadb", "oracle", "sqlite", "mssql"],
    "nosql": ["mongodb", "dynamodb", "cassandra", "redis", "couchbase", "neo4j", "firebase"],

    # Security
    "security engineering": ["oauth", "jwt", "iam", "sso", "owasp", "penetration testing", "encryption", "tls", "saml", "zero trust", "security"],

    # Mobile
    "mobile development": ["react native", "flutter", "ios", "android", "swift", "kotlin", "dart"],

    # Observability
    "observability": ["datadog", "prometheus", "grafana", "new relic", "splunk", "cloudwatch", "opentelemetry", "elk", "sentry", "monitoring"],
    "monitoring": ["datadog", "prometheus", "grafana", "new relic", "cloudwatch", "sentry", "elk"],

    # Message Queues
    "message queues": ["kafka", "rabbitmq", "sqs", "sns", "pubsub", "nats", "celery", "redis"],
}


def _matches_skill(user_skill_set: set[str], jskill_raw: str) -> bool:
    """Check if any skill in user_skill_set matches jskill_raw directly or via concept expansion."""
    jskill_lower = jskill_raw.lower().strip()
    if not jskill_lower:
        return False

    # 1. Direct or normalized match
    jskill_norm = SKILL_SYNONYMS.get(jskill_lower, jskill_lower)
    if jskill_lower in user_skill_set or jskill_norm in user_skill_set:
        return True

    # 2. Slash compound match (e.g. "React/Next.js")
    if "/" in jskill_lower:
        for sub in jskill_lower.split("/"):
            sub_s = sub.strip()
            sub_norm = SKILL_SYNONYMS.get(sub_s, sub_s)
            if sub_s in user_skill_set or sub_norm in user_skill_set:
                return True

    # 3. Concept Expansion: Job asks for concept (e.g. "Container Orchestration") -> user has concrete tool (Docker, Kubernetes)
    tools = TECH_CONCEPT_MAP.get(jskill_lower) or TECH_CONCEPT_MAP.get(jskill_norm)
    if tools:
        if any(t in user_skill_set or SKILL_SYNONYMS.get(t, t) in user_skill_set for t in tools):
            return True

    # 4. Reverse Concept: User has concept (e.g. "Cloud") -> job asks for "AWS"
    for concept, c_tools in TECH_CONCEPT_MAP.items():
        if (concept in user_skill_set or SKILL_SYNONYMS.get(concept, concept) in user_skill_set) and (jskill_lower in c_tools or jskill_norm in c_tools):
            return True

    # 5. Safe substring match for compounds (e.g., "react" in "react.js", "sql" in "postgresql")
    for u in user_skill_set:
        if len(u) >= 4 and (u in jskill_lower or jskill_lower in u):
            return True

    return False


MATCH_EXP_GAP_CAP = 45


def compute_manual_job_match(user: dict, job: dict) -> dict:
    """
    Compute match score for manual jobs using 5 signals:
      40% Skills | 25% YOE | 15% Recency | 10% Role | 10% Salary Quality
    """
    from datetime import datetime, timezone
    import re

    # ── Skills (40%) ──
    user_skills = user.get("skills", [])
    job_skills = job.get("skills", [])
    job_desc = (job.get("description") or "").lower()

    matched_disp, missing_disp = [], []
    skill_pct = 50

    if not job_skills and not job_desc:
        skill_pct = 50
    else:
        # Build normalized user skills set
        user_set = set()
        for s in user_skills:
            s_clean = str(s).lower().strip()
            if s_clean:
                user_set.add(s_clean)
                norm = SKILL_SYNONYMS.get(s_clean)
                if norm:
                    user_set.add(norm)

        matched_count = 0
        if job_skills:
            for raw_jskill in job_skills:
                if _matches_skill(user_set, raw_jskill):
                    matched_count += 1
                    matched_disp.append(raw_jskill)
                else:
                    missing_disp.append(raw_jskill)

            if matched_count == 0:
                skill_pct = 0
            elif len(missing_disp) == 0:
                # True 100% when every single skill is satisfied
                skill_pct = 100
            else:
                # Soft penalty for missing skills:
                # Prevents 15% drops from 20-item laundry lists, but prevents fake 100% scores when skills are missing!
                effective_missing = min(4, len(missing_disp))
                skill_pct = int((matched_count / (matched_count + 0.5 * effective_missing)) * 100)
                skill_pct = max(0, min(100, skill_pct))

        elif job_desc and user_set:
            for s in user_skills:
                s_lower = str(s).lower().strip()
                if not s_lower:
                    continue
                search_terms = [s_lower]
                if s_lower in SKILL_SYNONYMS:
                    search_terms.append(SKILL_SYNONYMS[s_lower])
                for concept, tools in TECH_CONCEPT_MAP.items():
                    if s_lower in tools:
                        search_terms.append(concept)

                found = any(re.search(r"\b" + re.escape(term) + r"\b", job_desc) for term in search_terms)
                if found:
                    matched_count += 1
                    matched_disp.append(s)
                else:
                    missing_disp.append(s)

            if matched_count == 0:
                skill_pct = 0
            elif len(missing_disp) == 0:
                skill_pct = 100
            else:
                effective_missing = min(3, len(missing_disp))
                skill_pct = int((matched_count / (matched_count + 0.5 * effective_missing)) * 100)
                skill_pct = max(0, min(100, skill_pct))
    # ── Experience (25%) ──
    user_exp = str(user.get("experience_level", "0")).strip()
    u_map = {"0": 0, "1": 1, "2": 2, "2_plus": 3, "3_5": 4, "5_plus": 6, "5+": 6}
    if user_exp.isdigit():
        u_exp_years = int(user_exp)
    else:
        u_exp_years = u_map.get(user_exp, 0)

    min_yoe = job.get("min_yoe") or job.get("experience_required") or 0
    if u_exp_years >= min_yoe:
        exp_pct = 100
        exp_note = f"✅ Meets experience ({min_yoe}+ yrs)"
    elif min_yoe - u_exp_years <= 1:
        exp_pct = 50
        exp_note = f"⚠️ Partial exp gap: needs {min_yoe}+ yrs, you have {u_exp_years}"
    else:
        exp_pct = 0
        exp_note = f"🔴 Exp gap: needs {min_yoe}+ yrs, you have {u_exp_years}"

    # ── Role Alignment (20%) ──
    from utils.constants import resolve_user_stream, compute_role_alignment, get_missing_title_tech
    user_role_info = resolve_user_stream(user.get("role_pref") or "other", user_skills)
    role_pct = compute_role_alignment(user_role_info, job)
    missing_title_tech = get_missing_title_tech(user_skills, job.get("title") or "")

    # ── Salary Quality ──
    salary = job.get("salary")
    has_salary = bool(salary and str(salary).strip() and str(salary).strip().lower() not in ["null", "none", "not disclosed", "n/a", "-"])
    
    if not has_salary:
        salary_pct = -20  # Penalty for not disclosing salary
    else:
        s_lower = str(salary).lower()
        if any(curr in s_lower for curr in ["$", "usd", "€", "£", "k"]):
            salary_pct = 100
        elif "lpa" in s_lower:
            nums = re.findall(r'\d+', s_lower)
            if nums:
                max_val = max(int(n) for n in nums)
                if max_val >= 15:
                    salary_pct = 100
                elif max_val >= 8:
                    salary_pct = 70
                else:
                    salary_pct = 40
            else:
                salary_pct = 50
        else:
            salary_pct = 50

    # ── Recency (15%) ──
    posted_at = job.get("posted_at")
    if posted_at:
        if isinstance(posted_at, str):
            try:
                from dateutil.parser import parse as parse_date
                posted_at = parse_date(posted_at)
            except Exception:
                posted_at = None

        if posted_at:
            if posted_at.tzinfo is None:
                posted_at = posted_at.replace(tzinfo=timezone.utc)
            age_seconds = (datetime.now(timezone.utc) - posted_at).total_seconds()
            age_days = max(0.0, age_seconds / 86400.0)
            if age_days <= 1.0:
                recency_pct = 100
            elif age_days <= 3.0:
                recency_pct = 85
            elif age_days <= 7.0:
                recency_pct = 70
            elif age_days <= 14.0:
                recency_pct = 50
            else:
                recency_pct = 0
        else:
            recency_pct = 50
    else:
        recency_pct = 50

    # ── Batch Year (tiebreaker / bonus, not weighted) ──
    user_batch = user.get("batch_year")
    eligible_batches = job.get("eligible_batches", [])
    if not eligible_batches:
        batch_pct = 100
        batch_note = "✅ Any batch eligible"
    elif user_batch in eligible_batches:
        batch_pct = 100
        batch_note = f"✅ Batch match ({user_batch})"
    else:
        batch_pct = 50
        batch_str = "/".join(str(b) for b in eligible_batches)
        batch_note = f"⚠️ Batch mismatch: Job requires {batch_str}, your batch is {user_batch or 'unknown'}"

    # ── Final Weighted Score (RFC-010 Specification) ──
    # 40% Skills | 25% Experience | 15% Recency | 20% Role Alignment
    raw_score = int(
        (skill_pct * 0.40) +
        (exp_pct   * 0.25) +
        (recency_pct * 0.15) +
        (role_pct  * 0.20)
    )

    # Non-tech title filter
    job_title = (job.get("title") or "").lower()
    _rfc018_vetoed = False
    try:
        from config import settings
        if settings.UNIFIED_JOB_FILTER:
            from utils.job_filter import DECISION_DROP, evaluate_role_purity
            if evaluate_role_purity(job.get("title") or "").decision == DECISION_DROP:
                raw_score = 0
                _rfc018_vetoed = True
    except Exception:
        pass
    if not _rfc018_vetoed:
        NON_TECH = ["marketing", "sales", "account executive", "hr ", "human resources", "recruiter", "finance", "legal", "customer", "advocacy", "content", "copywriter", "business", "operations", "vp ", "chief ", "director ", "counsel"]
        if any(kw in job_title for kw in NON_TECH) and not any(kw in job_title for kw in ["engineer", "developer"]):
            raw_score = 0

    # Gate 1: Conflicting Title Cap (role_pct == 0) -> Max 25%
    if role_pct == 0:
        raw_score = min(raw_score, 25)

    # Gate 2: Zero-Skill Prerequisite (matched_count == 0 when skills/desc present) -> Max 30%
    if (job_skills or job_desc) and matched_count == 0:
        raw_score = min(raw_score, 30)

    # Gate 3: Experience Gap Cap (gap >= 2 years) -> Max MATCH_EXP_GAP_CAP (45%)
    try:
        if float(min_yoe) - float(u_exp_years) >= 2:
            raw_score = min(raw_score, MATCH_EXP_GAP_CAP)
    except Exception:
        pass

    total_score = max(0, min(100, raw_score))
    return {
        "score": total_score,
        "skill_pct": skill_pct,
        "exp_pct": exp_pct,
        "role_pct": role_pct,
        "salary_pct": salary_pct,
        "recency_pct": recency_pct,
        "batch_pct": batch_pct,
        "matched": matched_disp,
        "missing": missing_disp,
        "missing_title_tech": missing_title_tech,
        "exp_note": exp_note,
        "batch_note": batch_note,
        "job_exp": min_yoe,
        "has_salary": has_salary,
    }


def format_job_list_message(
    jobs: list[dict],
    plan: str,
    total_count: int,
    user: dict = None,
    applied_job_ids: set = None,
    page: int = 1,
    total_active: int = 0,
    pro_delivered_count: int = 0,
) -> str:
    """Format a list of jobs for display."""
    showing = len(jobs)
    
    # Build dynamic stream label from user's role_pref
    stream_label = "Jobs"
    if user:
        role_pref = (user.get("role_pref") or "").strip()
        if role_pref and role_pref.lower() not in ("", "other", "fullstack"):
            # Title-case it nicely, e.g. "unity developer" -> "Unity Developer"
            stream_label = role_pref.title() + " Jobs"
        else:
            stream_label = "Jobs"
    
    if plan == "free":
        total_pages = max(1, (total_count + 4) // 5)
        header = f"🔍 *Latest {escape_md(stream_label)}* \\(Page {page} of {total_pages}\\)\n"
        header += "──────────────────\n\n"
    else:
        header = f"🔍 *{escape_md(stream_label)}* \\({showing} of {total_count} available\\)\n"
        header += "──────────────────\n\n"

    if applied_job_ids is None:
        applied_job_ids = set()

    lines = []
    for i, job in enumerate(jobs[:5]):
        is_applied = job.get("id") in applied_job_ids
        lines.append(_render_job_line(i + 1, job, user, plan, applied=is_applied))

    footer = "──────────────────\n"
    if plan == "free":
        if pro_delivered_count > 0:
            footer += f"⚡ *{pro_delivered_count} of today's matches were delivered to Pro members earlier\\.*\n"
        start_idx = (page - 1) * 5 + 1
        end_idx = (page - 1) * 5 + showing
        count_str = f"all {total_active}+" if total_active else "all"
        footer += escape_md(f"Showing jobs {start_idx}-{end_idx} of {total_count} latest • Upgrade Pro to browse {count_str} jobs")

    return header + "".join(lines) + footer


def _render_job_line(
    i: int,
    job: dict,
    user: dict,
    plan: str,
    applied: bool = False,
    viewed: bool = False,
    timing_line: str | None = None,
) -> str:
    """Helper to render a single job for list/feed views."""
    nums = ["1️⃣", "2️⃣", "3️⃣", "4️⃣", "5️⃣", "6️⃣", "7️⃣", "8️⃣", "9️⃣", "🔟"]
    if i <= len(nums):
        num = nums[i - 1]
    else:
        num = f"\\[{i}\\]"
        
    title = escape_md(job.get("title", "Untitled"))
    company = escape_md(job.get("company") or "Unknown Company")
    raw_loc_text = (job.get("location") or "Remote").strip()
    if len(raw_loc_text) > 100:
        raw_loc_text = raw_loc_text[:97].rstrip() + "..."
    location = escape_md(raw_loc_text)
    salary = escape_md(job.get("salary", "")) if job.get("salary") else ""
    raw_url = job.get("url", "") or ""
    url = raw_url.strip() if raw_url.strip().startswith("http") else ""
    skills_list = job.get("skills", [])
    skills_text = escape_md(", ".join(s.title() for s in skills_list[:6])) if skills_list else ""

    posted = ""
    posted_raw = job.get("posted_at") or job.get("posted_time")
    if posted_raw:
        from utils.helpers import format_job_freshness
        fresh_txt = format_job_freshness(
            posted_raw,
            first_seen_at=job.get("first_seen_at"),
            precision=job.get("posted_at_precision"),
            source_provider=job.get("source_provider"),
            short=True,
        )
        posted = f"⏰ {escape_md(fresh_txt)}"

    line = f"{num}  *{title}* \\- {company}\n"
    if applied:
        line += "     ✅ *Applied*\n"
    elif viewed:
        line += "     👀 *Viewed*\n"
    fit_label = job.get("_browse_label")
    if fit_label == "Stretch":
        line += "     🎯 _Stretch \\(2\\+ YOE gap\\)_\n"
    elif fit_label == "Partial fit":
        line += "     🔸 _Partial fit \\(partial skill match\\)_\n"
    elif fit_label == "Different stream":
        line += "     🔀 _Different stream \\(adjacent tech role\\)_\n"
        
    job_type = job.get("job_type", "full-time") or "full-time"
    duration = job.get("duration")
    
    subtitle_parts = [f"📍 {location}"]
    norm_job_type = str(job_type).lower().replace("-", "").replace(" ", "")
    if norm_job_type == "internship":
        if duration:
            subtitle_parts.append(escape_md(f"🎓 Internship ({duration})"))
        else:
            subtitle_parts.append("🎓 Internship")
    elif norm_job_type and norm_job_type not in ("fulltime", ""):
        subtitle_parts.append(escape_md(f"💼 {job_type.title()}"))
        
    raw_salary = (job.get("salary") or "").strip()
    if raw_salary and raw_salary.lower() not in ("not disclosed", "not specified", "undisclosed", "n/a", "none", "-"):
        subtitle_parts.append(f"💰 {escape_md(raw_salary)}")
        
    if posted:
        subtitle_parts.append(escape_md(posted))
        
    subtitle_joined = " • ".join(subtitle_parts)
    line += f"     {subtitle_joined}\n"

    role_category = job.get("role_category")
    if role_category:
        line += f"     💡 *Role Category:* {escape_md(role_category)}\n"

    if skills_text:
        line += f"     🏷 {skills_text}\n"
    
    if user is not None:
        job_exp = job.get("experience_required") or job.get("min_yoe") or 0
        details = compute_manual_job_match(user, job)
        score = details["score"]
        matched_skills = details["matched"]
        missing_skills = details["missing"]
        exp_note = details.get("exp_note")
        
        if plan in ("pro", "trial"):
            if score >= 70:
                match_text = f"🟢 *High Match* \\({score}%\\)"
            elif score >= 40:
                match_text = f"🟡 *Medium Match* \\({score}%\\)"
            else:
                match_text = f"🔴 *Low Match* \\({score}%\\)"
            
            line += f"     {match_text}\n"
            
            if matched_skills:
                m_text = ", ".join(s.title() for s in matched_skills[:4])
                line += f"     ✅ *Match:* {escape_md(m_text)}\n"
            if missing_skills:
                ms_text = ", ".join(s.title() for s in missing_skills[:3])
                line += f"     ⚠️ *Missing:* {escape_md(ms_text)}\n"
            
            if exp_note:
                if "gap" in exp_note.lower():
                    if "partial" in exp_note.lower():
                        line += f"     💡 *Experience:* Slight gap \\({escape_md(str(job_exp))}\\+ yrs req\\)\n"
                    else:
                        line += f"     💡 *Experience:* Gap \\({escape_md(str(job_exp))}\\+ yrs req\\)\n"
                else:
                    line += f"     ✅ *Experience:* Matches \\({escape_md(str(job_exp))}\\+ yrs\\)\n"
                    
            batch_req = job.get("batch_required")
            if batch_req and str(batch_req).lower() != "any":
                line += f"     🎓 *Batch:* {escape_md(str(batch_req))}\n"
                
        elif plan == "free":
            if score >= 70:
                line += "     🟢 *High Match*  🔒\n"
                line += "     \\[Upgrade to see breakdown\\]\n"
            elif score >= 40:
                line += "     🟡 *Partial Match*  🔒\n"
                line += "     \\[See which skills you're missing → Pro\\]\n"
            else:
                line += "     🔴 *Low Match*  🔒\n"
                line += "     \\[See what you're missing → Pro\\]\n"

    if timing_line:
        line += f"     {escape_md(timing_line)}\n"

    line += "\n"
    return line


def format_digest_timing_line(
    job: dict,
    pro_sent_map: dict[int, object] | None = None,
    now_utc=None,
    min_hours_prior: float = 2.0,
) -> tuple[str | None, str | None]:
    """Build an honest timing line for Free digest cards from DB alert logs or datetime-precision first_seen_at.

    Returns (text, kind) where kind is 'pro_alert', 'detected', or None.
    Never emits sub-day detection hours for date-only precision boards or missing timestamps.
    """
    from datetime import datetime, timezone
    from utils.helpers import DATETIME_PROVIDERS

    if now_utc is None:
        ref_now = datetime.now(timezone.utc)
    elif getattr(now_utc, "tzinfo", None) is None:
        ref_now = now_utc.replace(tzinfo=timezone.utc)
    else:
        ref_now = now_utc

    def _to_utc(val):
        if val is None:
            return None
        if isinstance(val, str):
            try:
                val = datetime.fromisoformat(val.replace("Z", "+00:00"))
            except Exception:
                return None
        if getattr(val, "tzinfo", None) is None:
            return val.replace(tzinfo=timezone.utc)
        return val.astimezone(timezone.utc)

    def _fmt_delta(hours_val: float) -> str:
        hrs = int(hours_val)
        if hrs < 24:
            return f"{hrs}h"
        days = max(1, hrs // 24)
        return f"{days}d"

    jid = job.get("id")
    if pro_sent_map and jid in pro_sent_map:
        earliest_utc = _to_utc(pro_sent_map.get(jid))
        if earliest_utc is not None:
            delta_h = (ref_now - earliest_utc).total_seconds() / 3600.0
            if delta_h >= min_hours_prior:
                return f"⚡ Pro members were alerted {_fmt_delta(delta_h)} earlier", "pro_alert"

    prec = job.get("posted_at_precision")
    if prec in ("date", "datetime"):
        effective_precision = prec
    elif (job.get("source_provider") or "").upper() in DATETIME_PROVIDERS:
        effective_precision = "datetime"
    else:
        effective_precision = "date"

    if effective_precision != "datetime":
        return None, None

    seen_utc = _to_utc(job.get("first_seen_at"))
    if seen_utc is None:
        return None, None

    det_h = (ref_now - seen_utc).total_seconds() / 3600.0
    if det_h >= min_hours_prior:
        return f"🕒 Detected {_fmt_delta(det_h)} before this digest", "detected"

    return None, None


def format_daily_feed_message(
    jobs: list[dict],
    plan: str,
    total_count: int,
    user: dict,
    new_jobs: dict | None = None,
    skill_tip: str | None = None,
    pro_delivered_count: int = 0,
    applied_job_ids: set[int] | None = None,
    viewed_job_ids: set[int] | None = None,
    pro_sent_map: dict[int, object] | None = None,
    now_utc=None,
) -> str:
    """Format the 12-job curated daily alert feed.

    Args:
        jobs: list of job dicts to display.
        plan: user's current plan (free/pro/trial).
        total_count: total active jobs in the pool (for footer).
        user: user dict (for match scoring display).
        new_jobs: dict with keys 'total' and 'remote' — count of new jobs
                  in the last 24 hours. If total > 0 a FOMO header
                  is injected at the top.
        skill_tip: optional skill gap tip string to inject at the footer
                   (e.g. "70% of your matched jobs require TypeScript").
        applied_job_ids: optional set of job IDs user already applied to.
        viewed_job_ids: optional set of job IDs user already clicked/viewed.
    """
    applied_set = applied_job_ids or set()
    viewed_set = viewed_job_ids or set()
    # ── Freshness header (Phase 1) ──────────────────────────────────────
    from config import settings
    use_gates = getattr(settings, "DIGEST_QUALITY_GATES", False)

    freshness_line = ""
    if new_jobs and new_jobs.get("total", 0) > 0:
        n = new_jobs["total"]
        r = new_jobs.get("remote", 0)
        remote_note = f", \\+{r} remote" if r > 0 else ""
        freshness_line = (
            f"🔔 *\\+{n} new job{'s' if n != 1 else ''} added in the last 24 hours{remote_note}\\!*\n"
            "━━━━━━━━━━━━━━━━━━\n\n"
        )

    if use_gates:
        if len(jobs) == 1:
            feed_title = "📅 *Today's Top Match*\n"
        elif len(jobs) == 2:
            feed_title = "📅 *Today's 2 Matches*\n"
        else:
            feed_title = "📅 *Your Curated Daily Feed*\n"
    else:
        feed_title = "📅 *Your Curated Daily Feed*\n"

    header = freshness_line + feed_title
    header += "━━━━━━━━━━━━━━━━━━\n\n"

    top_picks = jobs[:5]
    good_matches = jobs[5:12]

    lines = []

    pro_alert_timing_count = 0
    detected_timing_count = 0

    def _timing_for(job_item: dict) -> str | None:
        nonlocal pro_alert_timing_count, detected_timing_count
        if plan != "free":
            return None
        t_text, t_kind = format_digest_timing_line(job_item, pro_sent_map=pro_sent_map, now_utc=now_utc)
        if t_kind == "pro_alert":
            pro_alert_timing_count += 1
        elif t_kind == "detected":
            detected_timing_count += 1
        return t_text

    if top_picks:
        lines.append("🎯 *Top Picks*\n\n")
        for i, job in enumerate(top_picks, 1):
            jid = job.get("id")
            lines.append(_render_job_line(i, job, user, plan, applied=(jid in applied_set), viewed=(jid in viewed_set), timing_line=_timing_for(job)))

    if good_matches:
        lines.append("⚡ *Good Matches*\n\n")
        for i, job in enumerate(good_matches, len(top_picks) + 1):
            jid = job.get("id")
            lines.append(_render_job_line(i, job, user, plan, applied=(jid in applied_set), viewed=(jid in viewed_set), timing_line=_timing_for(job)))

    if plan == "free" and jobs:
        from loguru import logger
        logger.info(
            f"[FeedTiming] total={len(jobs)} pro_alert={pro_alert_timing_count} detected={detected_timing_count}"
        )

    footer = "━━━━━━━━━━━━━━━━━━\n"

    shown_count = len(jobs)
    remaining = max(0, total_count - shown_count)
    if plan == "free":
        if pro_delivered_count > 0:
            footer += f"⚡ *{pro_delivered_count} of today's matches were delivered to Pro members earlier\\.*\n"
        footer += f"🔒 \\+{remaining} more jobs available today\n"
        footer += "*Upgrade to unlock*\n"
    else:
        footer += f"✅ Showing top {shown_count} matches\n"
        if remaining > 0:
            footer += f"\\+{remaining} more available \\(use /jobs command with filters to explore\\)\n"

    fixed_note = escape_md("Today's edition stays fixed until 9:00 AM IST (use /jobs for live jobs)")
    footer += f"🕘 _{fixed_note}_\n"

    # ── Skill gap Pro Tip (Phase 4) ─────────────────────────────────────
    if skill_tip:
        footer += f"\n💡 *Pro Tip:* {escape_md(skill_tip)}\n"

    return header + "".join(lines) + footer




def job_detail_message(job: dict, plan: str = "free", user: dict = None, hr_reply: str = None) -> str:
    """Format single job detail view."""
    title = escape_md(job.get("title", "Untitled"))
    company = escape_md(job.get("company", "Unknown"))

    raw_loc = (job.get("location") or "").strip()
    workplace = (job.get("workplace_type") or "").strip().title()
    if workplace.lower() in ("on-site", "onsite", "in-office"):
        workplace = "On-site"
    elif workplace.lower() in ("remote", "wfh"):
        workplace = "Remote"
    elif workplace.lower() in ("hybrid",):
        workplace = "Hybrid"

    if not raw_loc:
        formatted_loc = "Remote" if workplace == "Remote" else ("Remote / Global" if not workplace else f"Global ({workplace})")
    elif raw_loc.lower() in ("remote", "remote - us", "remote - global", "remote - india"):
        formatted_loc = "Remote"
    else:
        if any(w in raw_loc.lower() for w in ("(remote)", "(hybrid)", "(on-site)", "(onsite)")):
            formatted_loc = raw_loc
        elif workplace in ("Remote", "Hybrid", "On-site"):
            formatted_loc = f"{raw_loc} ({workplace})"
        else:
            formatted_loc = raw_loc

    location = escape_md(formatted_loc)
    salary = escape_md(job.get("salary", "")) if job.get("salary") else "Not specified"
    job_type = job.get("job_type", "full-time")
    duration = job.get("duration")
    
    subtitle_parts = [f"📍 {location}"]
    if job_type.lower() == "internship":
        if duration:
            subtitle_parts.append(escape_md(f"🎓 Internship ({duration})"))
        else:
            subtitle_parts.append("🎓 Internship")
    elif job_type.lower() != "full-time":
        subtitle_parts.append(escape_md(f"💼 {job_type.title()}"))
        
    if job.get("salary"):
        subtitle_parts.append(f"💰 {salary}")
    else:
        subtitle_parts.append("💰 Not specified")
        
    subtitle_str = " \\| ".join(subtitle_parts)
    
    posted_raw = job.get("posted_time") or job.get("posted_at")
    posted_str = ""
    if posted_raw:
        from utils.helpers import format_job_freshness
        fresh_txt = format_job_freshness(
            posted_raw,
            first_seen_at=job.get("first_seen_at"),
            precision=job.get("posted_at_precision"),
            source_provider=job.get("source_provider"),
        )
        posted_str = f"⏰ {escape_md(fresh_txt)}\n"

    raw_url = job.get("url", "") or ""
    url = raw_url.strip() if raw_url.strip().startswith("http") else ""
    exp_req = job.get("experience_required")
    skills_list = job.get("skills", [])
    
    if skills_list:
        skills_text = escape_md(" • ".join(s.title() for s in skills_list))
    else:
        skills_text = "None listed"

    batch_str = ""
    batch_req = job.get("batch_required")
    if batch_req and str(batch_req).lower() != "any":
        batch_str = f"\n🎓 Batch: {escape_md(str(batch_req))}"
        
    match_section = ""
    if user is not None:
        job_exp = job.get("experience_required") or job.get("min_yoe") or 0
        if job.get("is_manual"):
            details = compute_manual_job_match(user, job)
        else:
            user_skills = user.get("skills", [])
            user_exp = str(user.get("experience_level", "0"))
            details = compute_match_details(user_skills, skills_list, user_exp, job_exp)

        score = details["score"]
        matched_skills = details["matched"]
        missing_skills = details["missing"]
        exp_note = details.get("exp_note")

        if plan in ("pro", "trial"):
            if score >= 70:
                badge = f"🟢 *High Match* \\({score}%\\)"
            elif score >= 40:
                badge = f"🟡 *Medium Match* \\({score}%\\)"
            else:
                badge = f"🔴 *Low Match* \\({score}%\\)"
            
            match_section += f"\n\n🎯 *Match Insight*\n\n{badge}\n"
            
            if matched_skills:
                m_text = ", ".join(s.title() for s in matched_skills)
                match_section += f"✅ *Match:* {escape_md(m_text)}\n"
            if missing_skills:
                ms_text = ", ".join(s.title() for s in missing_skills)
                match_section += f"⚠️ *Missing:* {escape_md(ms_text)}\n"
                
            if exp_note:
                if "gap" in exp_note.lower():
                    if "partial" in exp_note.lower():
                        match_section += f"\n💡 *Experience:* Slight gap \\({escape_md(str(job_exp))}\\+ yrs required\\)\n"
                    else:
                        match_section += f"\n💡 *Experience:* Gap \\({escape_md(str(job_exp))}\\+ yrs required\\)\n"
                else:
                    match_section += f"\n✅ *Experience:* Matches \\({escape_md(str(job_exp))}\\+ yrs\\)\n"
        else:
            if score >= 70:
                match_section = (
                    "\n\n🎯 *Match Insight*\n\n"
                    "👆 *You're a strong match for this one\\.*\n"
                    "Upgrade to see your full skill breakdown\\.\n"
                )
            elif score >= 40:
                match_section = (
                    "\n\n🎯 *Match Insight*\n\n"
                    "⚠️ *You're a partial match for this one\\.*\n"
                    "Upgrade to see which skills you're missing\\.\n"
                )
            else:
                match_section = (
                    "\n\n🎯 *Match Insight*\n\n"
                    "⚠️ *You might be underqualified for this one\\.*\n"
                    "Upgrade to see which skills you're missing\\.\n"
                )

    cat_str = f"💡 *Role Category:* {escape_md(job['role_category'])}\n" if job.get("role_category") else ""

    return (
        f"*{title} \\- {company}*\n\n"
        f"{subtitle_str}\n"
        f"{cat_str}"
        f"{posted_str}\n"
        f"🏷 *Skills*\n{skills_text}\n"
        f"{batch_str}"
        f"{match_section}\n"
        "──────────────────\n"
        "What would you like to do?"
    )


def no_jobs_found() -> str:
    return (
        "😔 *No matching jobs found right now*\n\n"
        "Try updating your skills or location in ⚙️ Settings\\.\n\n"
        "Check back later, we scan new roles daily\\!"
    )


# ──────────────────────────────────────────────
# Cover Letter
# ──────────────────────────────────────────────

def generating_cover_letter(mode_display: str) -> str:
    return f"⏳ Generating your cover letter\\.\\.\\.\n\n{escape_md(mode_display)}\n\\(This takes a few seconds\\)"


def cover_letter_result(job_title: str, company: str, letter: str, footer: str = "") -> str:
    title = escape_md(f"{job_title} at {company}")
    body = letter.replace("\\", "\\\\").replace("`", "\\`")
    
    msg = (
        f"✅ *Your Cover Letter: {title}*\n\n"
        f"```text\n{body}\n```\n\n"
        "👆 *Tap the box above to instantly copy it\\!*\n"
    )
    if footer:
        msg += f"\n{footer}"
    return msg


def cover_letter_limit_hit(used: int, max_cl: int, reset_date: str, pricing: dict | None = None) -> str:
    price_block = _pricing_block(pricing)
    return (
        "You've written your cover letter for today\\.\n\n"
        "Most callbacks come from applications where "
        "the cover letter is tailored, not copy\\-pasted\\. "
        "With 1/day you can only properly apply to 1 job\\.\n\n"
        "Pro members average 4 tailored applications per day\\. "
        "That's 4x more shots at getting hired\\.\n\n"
        f"{price_block}\n"
        f"_Resets: {escape_md(reset_date)}_"
    )


def no_resume_error() -> str:
    return (
        "📄 Please upload your resume first with /resume\\. "
        "I need it to write a personalised cover letter\\."
    )


def quality_mode_upgrade() -> str:
    return (
        "✨ Quality mode uses Llama 3 70B for richer writing\\.\n"
        "Available on *Pro\\+* \\(₹699/mo\\) and *Premium*\\."
    )


# ──────────────────────────────────────────────
# Auto-Apply
# ──────────────────────────────────────────────




# ──────────────────────────────────────────────
# Resume
# ──────────────────────────────────────────────

def resume_status(filename: str | None, uploaded: bool) -> str:
    if uploaded and filename:
        return (
            f"📄 *Your Resume*\n\n"
            f"Status: ✅ Uploaded \\({escape_md(filename)}\\)\n\n"
            "What would you like to do?"
        )
    return (
        "📄 *Resume*\n\n"
        "You haven't uploaded your resume yet\\.\n\n"
        "Upload it once, and I'll use it for every cover letter "
        "and auto\\-apply automatically\\.\n\n"
        "Send me your resume as a PDF file \\(max 5MB\\)\\."
    )


def resume_uploaded_success(filename: str) -> str:
    return f"✅ Resume uploaded successfully\\! \\({escape_md(filename)}\\)"


# ──────────────────────────────────────────────
# ATS Analyzer
# ──────────────────────────────────────────────

def ats_result(result: dict) -> str:
    score = result["score"]
    bar = "\U0001f7e9" * (score // 10) + "\u2b1c" * (10 - score // 10)

    # Safely escape each keyword individually before joining
    def safe_list(items: list) -> str:
        if not items: return ""
        return escape_md(", ".join(str(i) for i in items))

    matching = safe_list(result.get("matching_keywords", [])[:8])
    missing_hard = safe_list(result.get("missing_hard_skills", [])[:8])
    missing_soft = safe_list(result.get("missing_soft_tech_skills", [])[:8])
    tech_found = safe_list(result.get("tech_found", [])[:6])

    # Escape each suggestion line independently
    suggestions = "\n".join(
        f"• {escape_md(str(s))}" for s in result.get("suggestions", [])
    )

    matching_line = f"✅ *Matching:* {matching}" if matching else "✅ *Matching:* None"
    missing_hard_line = f"❌ *Missing Tech:* {missing_hard}" if missing_hard else "❌ *Missing Tech:* None"
    missing_soft_line = f"⚠️ *Missing Concepts:* {missing_soft}" if missing_soft else ""
    tech_found_line = f"🔧 *Tech Found:* {tech_found}" if tech_found else "🔧 *Tech Found:* None"

    msg = (
        f"📊 *ATS Match Score: {score}%*\n"
        f"{bar}\n\n"
        f"{matching_line}\n"
        f"{missing_hard_line}\n"
    )
    if missing_soft_line:
        msg += f"{missing_soft_line}\n"
    
    msg += f"\n{tech_found_line}\n"
    if suggestions:
        msg += f"\n💡 *Suggestions:*\n{suggestions}"
    return msg


# ──────────────────────────────────────────────
# Upgrade
# ──────────────────────────────────────────────

def _pricing_block(pricing: dict | None) -> str:
    """Helper: returns the early adopter or regular pricing block for limit messages."""
    if not pricing:
        return ""
    if pricing.get("is_early_adopter_active"):
        price = pricing['current_price']
        reg = pricing['regular_price']
        days = pricing['days_remaining']
        return (
            f"🔥 Early adopter offer: ₹{price}/mo\n"
            f"Regular price after {days} days: ₹{reg}/mo"
        )
    return f"Pro: ₹{pricing.get('current_price', 99)}/mo"


def _format_pro_upgrade_message(pricing: dict | None, bot_name: str = "Froncy", tracked_count: int | None = None) -> str:
    """Shared outcome-first Pro upgrade page (RFC-016 Release C, recoverable via UPGRADE_COPY_V2)."""
    from config import settings
    from db.company_prefs import FREE_FOLLOW_LIMIT
    from utils.helpers import format_tracked_companies_count
    from utils.limits import get_limit

    price_val = (pricing or {}).get("current_price")
    if not getattr(settings, "UPGRADE_COPY_V2", True):
        price_str = f"₹{price_val}/month" if price_val else "Monthly Plan"
        return (
            f"🚀 *{escape_md(bot_name)} Pro*\n\n"
            f"💎 *{escape_md(price_str)}*\n\n"
            "━━━━━━━━━━━━━━━━━━━━\n\n"
            "*Stop searching\\. Get relevant jobs delivered to you\\.*\n\n"
            f"{escape_md(bot_name)} monitors 500\\+ company career pages we track and sends you job opportunities matching your skills and experience directly on Telegram\\.\n\n"
            "*What Pro unlocks:*\n\n"
            "⚡ New\\-match Telegram alerts\n\n"
            "📬 8 curated jobs daily \\(Free: 5\\)\n\n"
            "🎯 Full match scores \\& skill\\-gap analysis\n\n"
            "🏢 Unlimited company watchlist\n\n"
            "🔎 Browse active jobs with advanced filters\n\n"
            "📋 Application tracking \\& follow\\-up reminders\n\n"
            "━━━━━━━━━━━━━━━━━━━━\n\n"
            "Renews monthly\\. Cancel anytime in Settings\\."
        )

    free_follows = FREE_FOLLOW_LIMIT
    free_apps = get_limit("free", "application_tracking_max") or 10
    free_browse = get_limit("free", "browse_max") or 10
    pro_browse = get_limit("pro", "browse_max") or 200
    free_digest = get_limit("free", "jobs_per_day") or 5

    count_str = format_tracked_companies_count(tracked_count)
    portal_phrase = (
        f"the {escape_md(count_str)} company career pages we monitor"
        if count_str != "curated"
        else "the company career pages we monitor"
    )

    if price_val:
        price_int = int(price_val)
        daily_val = round(float(price_val) / 30.0, 1)
        price_label = escape_md(f"₹{price_int}/month")
        daily_label = escape_md(f"~₹{daily_val}/day")
        price_block = f"💎 *{price_label}* _\\({daily_label}\\)_"
    else:
        price_block = "💎 *Monthly Pro Pass*"

    return (
        f"🚀 *{escape_md(bot_name)} Pro*\n\n"
        f"{price_block}\n\n"
        "━━━━━━━━━━━━━━━━━━━━\n\n"
        "*Apply in the first wave — don't wait for tomorrow's 9 AM digest\\.*\n\n"
        f"Free sends a daily 9 AM summary\\. Pro alerts you on Telegram as soon as matching openings are detected from {portal_phrase}\\.\n\n"
        "*What Pro unlocks:*\n\n"
        "⚡ *Early Career\\-Page Alerts* \\— pinged on Telegram as roles are detected\n"
        f"📬 *Up to 8 Curated Digest Roles* \\(Free: {free_digest}\\)\n"
        f"🏢 *Unlimited Company Watchlist* \\(Free: {free_follows} companies\\)\n"
        "🎯 *Full Match % \\& Missing\\-Skills Breakdown* on every role\n"
        f"🔎 *Browse Up to {pro_browse} Filtered Roles* \\(Free: latest {free_browse}\\)\n"
        f"📋 *Unlimited App Tracker \\& Reminders* \\(Free: {free_apps} apps\\)\n\n"
        "━━━━━━━━━━━━━━━━━━━━\n\n"
        "_Renews monthly · Cancel anytime in Settings\\._"
    )


def upgrade_early_adopter_message(pricing: dict | None, bot_name: str = "Froncy", tracked_count: int | None = None) -> str:
    """Dynamic upgrade message for Pro tier."""
    return _format_pro_upgrade_message(pricing, bot_name=bot_name, tracked_count=tracked_count)


def upgrade_regular_message(pricing: dict | None, bot_name: str = "Froncy", tracked_count: int | None = None) -> str:
    """Dynamic upgrade message after early adopter period ends."""
    return _format_pro_upgrade_message(pricing, bot_name=bot_name, tracked_count=tracked_count)


def upgrade_plans(current_plan: str) -> str:
    """Legacy fallback — handlers now call upgrade_early_adopter_message or upgrade_regular_message."""
    return _format_pro_upgrade_message(None, bot_name="Froncy")


# ──────────────────────────────────────────────
# Settings & Status
# ──────────────────────────────────────────────

def settings_menu() -> str:
    return (
        "⚙️ *Settings & Preferences*\n\n"
        "Manage your job matching profile, target companies, and alert settings below:"
    )


def notification_settings_message(user: dict, bot_name: str = "Froncy") -> str:
    """Renders user-facing Notification Preferences overview."""
    from datetime import datetime, timezone
    from zoneinfo import ZoneInfo
    now = datetime.now(timezone.utc)
    paused_until = user.get("alerts_paused_until")
    
    pause_status_line = ""
    if paused_until:
        if hasattr(paused_until, "tzinfo") and paused_until.tzinfo is None:
            paused_until = paused_until.replace(tzinfo=timezone.utc)
        if paused_until > now:
            ist_time = paused_until.astimezone(ZoneInfo("Asia/Kolkata"))
            pause_status_line = f"⚠️ *Alerts are PAUSED until {ist_time.strftime('%b %d, %I:%M %p')} IST*\n\n"

    alert_time = user.get("alert_time", "09:00")
    is_pro = user.get("plan") in ("pro", "trial", "proplus", "premium")

    items = []
    if is_pro:
        items.append("🚨 *Instant Drops:* Real\\-time alerts when new jobs match your profile")
    items.append(f"📬 *Daily Morning Feed:* Top curated jobs at {escape_md(alert_time)} IST")
    items.append(r"🌙 *Silent Night:* Silent delivery between 10 PM to 8 AM IST \(no buzzer\)")
    items.append("🌆 *Evening Nudge:* 6:30 PM reminder for saved jobs")
    items.append("📊 *Friday Review:* Weekly application progress & skill insights")

    body_text = "\n\n".join(items)

    return (
        f"🔔 *Notification Preferences*\n\n"
        f"{pause_status_line}"
        f"Customize what notifications you receive from {escape_md(bot_name)}:\n\n"
        f"{body_text}\n\n"
        f"_Tap any button below to toggle on or off:_"
    )


def user_status(user: dict) -> str:
    from datetime import datetime, timezone

    plan = user.get("plan", "free")
    is_trial = user.get("is_trial", False)
    trial_expires = user.get("trial_expires_at")

    # ── Plan badge ──
    if plan == "pro" and not is_trial:
        early_tag = " 🔒 Early Adopter" if user.get("is_early_adopter") else ""
        expires_at = user.get("plan_expires_at")
        date_str = expires_at.strftime("%b %d, %Y") if expires_at else "Unknown"
        sub_status = user.get("subscription_status", "")
        if sub_status == "cancelled":
            plan_label = escape_md(f"💎 Pro{early_tag} (active till {date_str}, Cancelled)")
        else:
            plan_label = escape_md(f"💎 Pro{early_tag} (renews {date_str})")
    elif is_trial and trial_expires:
        now = datetime.now(timezone.utc)
        remaining = trial_expires - now
        hours = max(0, int(remaining.total_seconds() / 3600))
        if hours > 0:
            plan_label = escape_md(f"⭐️ Pro Trial ({hours}h left)")
        else:
            plan_label = escape_md("🆓 Free (trial ended)")
            plan = "free"  # treat as free for limit display
            is_trial = False
    elif plan == "proplus":
        plan_label = "🚀 Pro\\+"
    elif plan == "premium":
        plan_label = "💎 Premium"
    else:
        plan_label = "🆓 Free"

    # ── Skills ──
    skills = escape_md(", ".join(user.get("skills", []))) or "None"

    # ── Role ──
    role_pref = user.get("role_pref")
    role_display = escape_md(str(role_pref).title()) if role_pref else "Fullstack"

    # ── Location ──
    loc_map = {"remote": "🌏 Remote", "india": "🇮🇳 India", "both": "🌐 Both"}
    location = escape_md(loc_map.get(user.get("location_pref", "remote"), "Remote"))

    # ── Alert time ──
    alert_time = escape_md(user.get("alert_time", "09:00"))

    # ── Experience ──
    exp_raw = user.get("experience_level", "0") or "0"
    exp_display_map = {"0": "Fresher (0 yrs)", "1": "1 Year", "2": "2 Years", "3_5": "3-5 Years", "5_plus": "5+ Years", "5+": "5+ Years"}
    exp_display = escape_md(exp_display_map.get(str(exp_raw), str(exp_raw)))

    # ── Batch year ──
    batch_year = user.get("batch_year")
    batch_display = escape_md(str(batch_year)) if batch_year else "Not set"

    return (
        f"📊 *Your Status*\n\n"
        f"*Plan:* {plan_label}\n"
        f"*Role:* {role_display}\n"
        f"*Skills:* {skills}\n"
        f"*Location:* {location}\n"
        f"*Alert Time:* {alert_time} IST\n"
        f"*YOE:* {exp_display}\n"
        f"*Batch:* {batch_display}"
    )


def confirm_delete() -> str:
    return (
        "⚠️ *Delete Account*\n\n"
        "This will permanently delete:\n"
        "• Your profile and preferences\n"
        "• Saved jobs and application history\n\n"
        "*This action cannot be undone\\!*"
    )


def account_deleted() -> str:
    return "✅ Your account and all data have been permanently deleted\\. Goodbye\\! 👋"


# ──────────────────────────────────────────────
# Error Messages
# ──────────────────────────────────────────────

def error_ai_failed() -> str:
    return "❌ Sorry, an unexpected error occurred\\. Please try again in a moment\\."


def error_job_not_found() -> str:
    return "❌ This job listing may have been removed\\."


def error_rate_limit() -> str:
    return "⏳ Slow down\\! Please wait 30 seconds before trying again\\."


def error_subscription_expired() -> str:
    return "⚠️ Your plan has expired\\. Renew to continue using premium features\\."


def help_message(bot_name: str = "Froncy") -> str:
    return (
        f"ℹ️ *{escape_md(bot_name)} Help*\n\n"
        "*Commands:*\n"
        "/start: Open bot / main menu\n"
        "/menu: Show main menu\n"
        "/jobs: View today's job listings\n"
        "/profile: View & update your matching profile\n"
        "/saved: View saved jobs\n"
        "/settings: Change preferences\n"
        "/upgrade: View subscription plans\n"
        "/status: Your plan \\& usage stats\n"
        "/help: This help message\n"
        "/cancel: Cancel current flow\n"
        "/delete\\_account: Delete all your data"
    )
