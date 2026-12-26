"""All settings come from the environment. See .env.example."""
import json
import os
from datetime import datetime, timedelta, timezone
from pathlib import Path

IST = timezone(timedelta(hours=5, minutes=30))
ROOT = Path(__file__).parent


def _flag(name, default="0"):
    return os.getenv(name, default).lower() in ("1", "true", "yes")


class Settings:
    def __init__(self):
        self.database_url = os.getenv("DATABASE_URL", "sqlite:///./ndr.db")
        if self.database_url.startswith(("postgres://", "postgresql://")):
            self.database_url = "postgresql+psycopg://" + self.database_url.split("://", 1)[1]
        self.tms_base_url = os.getenv("TMS_BASE_URL", "https://d2fx6o52qv8n2b.cloudfront.net").rstrip("/")
        self.tms_api_key = os.getenv("TMS_API_KEY", "")
        self.tms_timeout = float(os.getenv("TMS_TIMEOUT", "8"))
        self.tms_attempts = int(os.getenv("TMS_ATTEMPTS", "6"))
        self.tms_backoff = float(os.getenv("TMS_BACKOFF", "0.4"))
        self.tms_rpm = int(os.getenv("TMS_RPM", "28"))  # documented limit is 30
        self.eval_hooks = _flag("EVAL_HOOKS_ENABLED")
        self.ops_token = os.getenv("OPS_TOKEN", "")
        # A login that may be published. It cannot act on conversations started by the test hooks.
        self.demo_token = os.getenv("DEMO_TOKEN", "")
        self.webhook_secret = os.getenv("WEBHOOK_SECRET", "")
        self.site_verification = os.getenv("GOOGLE_SITE_VERIFICATION", "")  # proves site ownership to Search Console
        self.worker = _flag("WORKER_ENABLED", "1")
        self.poll_seconds = int(os.getenv("POLL_SECONDS", "300"))
        self.max_new_per_poll = int(os.getenv("MAX_NEW_PER_POLL", "2500"))
        self.reminder_minutes = int(os.getenv("REMINDER_MINUTES", "120"))
        self.handoff_minutes = int(os.getenv("HANDOFF_MINUTES", "240"))  # silence after the reminder
        # We only message customers first during these IST hours. Replies are always answered.
        self.contact_hours = tuple(int(h) for h in os.getenv("CONTACT_HOURS", "9-21").split("-"))
        # Any OpenAI-compatible chat completions endpoint. Without a key, rules are used alone.
        self.llm_base_url = os.getenv("LLM_BASE_URL", "https://api.openai.com/v1").rstrip("/")
        self.llm_api_key = os.getenv("LLM_API_KEY", "")
        self.llm_model = os.getenv("LLM_MODEL", "")
        self.llm_inr_per_1k_tokens = float(os.getenv("LLM_INR_PER_1K_TOKENS", "0"))
        self.brands = json.loads((ROOT / "brands.json").read_text(encoding="utf-8"))

    def brand(self, name):
        return {**self.brands["default"], **self.brands.get(name or "", {})}


settings = Settings()


def contact_hours():
    start, end = settings.contact_hours
    return start <= now().hour < end


def now():
    """Current time in IST. Tests replace this."""
    return datetime.now(IST)
