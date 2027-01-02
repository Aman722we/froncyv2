import os
from pydantic_settings import BaseSettings
from pydantic import Field


class Settings(BaseSettings):
    """Application settings loaded from .env file."""

    # Telegram
    TELEGRAM_BOT_TOKEN: str
    WEBHOOK_URL: str = ""  # Only needed in production
    ADMIN_TELEGRAM_ID: int = 0  # Your personal Telegram ID for admin alerts

    # Database (Supabase PostgreSQL)
    DATABASE_URL: str
    SUPABASE_URL: str = ""
    SUPABASE_KEY: str = ""

    # AI — Legacy NVIDIA / Groq vars (kept for backward compatibility)
    NVIDIA_BASE_URL: str = "https://api.groq.com/openai/v1"
    NVIDIA_API_KEY_70B: str
    NVIDIA_API_KEY_8B: str
    NVIDIA_MODEL_70B: str = "openai/gpt-oss-120b"
    NVIDIA_MODEL_8B: str = "llama-3.1-8b-instant"  # Fast text completion model on Groq — not agentic

    # AI — Multi-Provider Free-Tier Router (optional; overrides legacy NVIDIA_* when any key is set)
    LLM_STRATEGY: str = "fallback"           # "fallback" (ordered) or "round_robin" (public JDs only)
    LLM_JOB_TIMEOUT_SECONDS: int = 30        # Hard per-job wall-clock cap for extract_job_metadata()
    LLM_ADMIN_ALERT_COOLDOWN_SECONDS: int = 3600  # Throttle Telegram admin LLM-outage alerts (1/hr)
    VERCEL_AI_GATEWAY_BASE_URL: str = "https://ai-gateway.vercel.sh/v1"
    VERCEL_AI_GATEWAY_API_KEY: str = ""
    VERCEL_AI_GATEWAY_MODEL: str = "openai/gpt-oss-120b"
    GEMINI_BASE_URL: str = "https://generativelanguage.googleapis.com/v1beta/openai"
    GEMINI_API_KEY: str = ""
    GEMINI_MODEL: str = "gemini-2.5-flash"   # Set to live free-tier Flash model shown in AI Studio
    GROQ_BASE_URL: str = "https://api.groq.com/openai/v1"
    GROQ_API_KEY: str = ""
    GROQ_MODEL: str = "openai/gpt-oss-20b"

    # Payments — Razorpay
    RAZORPAY_KEY_ID: str = ""
    RAZORPAY_KEY_SECRET: str = ""
    RAZORPAY_WEBHOOK_SECRET: str = ""  # Separate secret you set in Razorpay webhook config

    # App Config
    ENVIRONMENT: str = "development"
    ENABLE_COVER_LETTER: bool = False  # RFC-009: Cover letters deprecated to focus 100% on job discovery
    MAX_COVER_LETTERS_FREE: int = 3
    ENABLE_FREE_TRIAL: bool = False  # Disabled for 1-on-1 sprint: new users start on Free plan

    # Job Pipeline & Freshness Config (RFC-001 v2)
    JOB_INGEST_MAX_AGE_DAYS: int = 7       # Drop jobs older than 7 days at gatekeeper (pre-LLM)
    JOB_RETENTION_DAYS: int = 14          # Decoupled DB retention: soft-delete jobs after 14 days
    ALERT_FRESHNESS_MAX_HOURS: int = 24    # Only trigger real-time instant alerts for jobs <= 24h old with verified ATS timestamp
    WORKDAY_BATCH_SIZE: int = 5            # Max Workday portals scanned per hourly cycle (rotating oldest-first)
    WORKDAY_MAX_DETAILS_PER_RUN: int = 15  # Max detail GETs per Workday board per run (caps first-sync bursts)
    WORKDAY_PROXY_URL: str = ""            # Optional proxy URL for Workday requests only

    # RFC-015 Release 1: Digest Quality Gates (default False for controlled rollout)
    DIGEST_QUALITY_GATES: bool = False
    DIGEST_MIN_ROLE_ALIGNMENT: int = 40    # Min compute_role_alignment score for Digest
    DIGEST_MIN_SCORE: int = 45             # Min match score for Digest (admits Gate-3-capped +2 YOE stretch roles, blocks <45 noise)
    DIGEST_MAX_JOB_SHARE: float = 0.40     # Max share of a batch's digests an unfollowed job may fill

    # Browse (/jobs) soft-ranking rollout flag (Step 1: isolated to Browse only)
    BROWSE_SOFT_RANKING: bool = False
    BROWSE_SOFT_RANKING_TEST_USERS: str = ""  # Optional comma-separated telegram_ids for phone QA before global rollout

    # RFC-016 Release C: Outcome-first Pro upgrade & funnel copy (recoverable via flag)
    UPGRADE_COPY_V2: bool = True

    # RFC-018: Unified Job Filtering, Role Purity & Geo-Eligibility Engine (default False for shadow/rollout)
    UNIFIED_JOB_FILTER: bool = False

    # RFC-019: First 5 Instant Alerts Free (B-008) — default False until migration + UNIFIED_JOB_FILTER=true
    FREE_INSTANT_ALERTS_ENABLED: bool = False
    FREE_INSTANT_ALERTS_LIMIT: int = 5
    FREE_INSTANT_ALERTS_MIN_SCORE: int = 65
    FREE_INSTANT_ALERTS_MIN_GAP_HOURS: int = 4
    FREE_INSTANT_ALERTS_MAX_PER_CRAWL: int = 1
    FREE_INSTANT_ALERTS_BOT_IDS: str = "1"
    FREE_INSTANT_ALERTS_TEST_USERS: str = ""

    # Shared Brain / Google Sheets Ecosystem Sync (B-009)
    GOOGLE_SERVICE_ACCOUNT_JSON: str = ""
    COMMAND_SHEET_ID: str = ""

    # Development Overrides
    DEV_TELEGRAM_BOT_TOKEN: str = ""
    DEV_DATABASE_URL: str = ""
    DEV_SUPABASE_URL: str = ""
    DEV_SUPABASE_KEY: str = ""

    class Config:
        env_file = ".env"
        env_file_encoding = "utf-8"
        extra = "ignore"

    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        if self.ENVIRONMENT == "development":
            if self.DEV_TELEGRAM_BOT_TOKEN:
                self.TELEGRAM_BOT_TOKEN = self.DEV_TELEGRAM_BOT_TOKEN
            if self.DEV_DATABASE_URL:
                self.DATABASE_URL = self.DEV_DATABASE_URL
        
        # Override with DEV tokens if provided (regardless of ENVIRONMENT so test bots can run anywhere)
        if self.DEV_SUPABASE_URL:
            self.SUPABASE_URL = self.DEV_SUPABASE_URL
        if self.DEV_SUPABASE_KEY:
            self.SUPABASE_KEY = self.DEV_SUPABASE_KEY


# Singleton settings instance
settings = Settings()
