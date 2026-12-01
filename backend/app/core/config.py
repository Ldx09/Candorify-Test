from typing import Literal

from pydantic import field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

DEV_SECRET_PLACEHOLDERS = {"", "change-me", "REPLACE_WITH_RANDOM_STRING", "your-generated-secret"}


class Settings(BaseSettings):
    """Settings are read from backend/.env locally, or from the host's environment variables in production.
    See docs/SETUP.md for the full list and safe defaults."""

    ENV: Literal["development", "production"] = "development"

    DATABASE_URL: str  # required, e.g. postgresql+psycopg://user:pass@host:5432/candorify
    JWT_SECRET: str  # required, long random string (at least 32 characters in production)
    JWT_ALGORITHM: str = "HS256"
    # Login lifetime: SESSION_HOURS normally, REMEMBER_ME_DAYS when "keep me signed in" is ticked.
    SESSION_HOURS: int = 24
    REMEMBER_ME_DAYS: int = 30

    # Only these frontend origins may call the API from a browser / the Tauri window.
    CORS_ORIGINS: list[str] = [
        "http://localhost:1420",   # Tauri dev server
        "tauri://localhost",       # Tauri app on Mac/Linux
        "http://tauri.localhost",  # Tauri app on Windows
    ]

    # Retention: stored bills are deleted automatically this many days after upload.
    RETENTION_DAYS: int = 30
    RETENTION_SWEEP_MINUTES: int = 60  # how often the automatic sweep runs (0 = never; run the script instead)

    # Gemini (Google AI Studio) for translation. Without a key, everything is shown in English.
    GEMINI_API_KEY: str | None = None
    # Optional second key (e.g. from another Google account). Used automatically when the main key is out of
    # quota (429), not allowed (401/403), invalid, or Gemini has a server error (5xx).
    GEMINI_API_KEY_BACKUP: str | None = None
    GEMINI_MODEL: str = "gemini-2.5-flash"
    GEMINI_TIMEOUT_SECONDS: float = 20.0

    # Stripe (Premium plan). Leave the keys empty and Premium simply shows as unavailable.
    # Test keys start with sk_test_ / pk_test_ (Stripe Dashboard > Developers > API keys).
    STRIPE_SECRET_KEY: str | None = None
    STRIPE_PUBLISHABLE_KEY: str | None = None
    STRIPE_WEBHOOK_SECRET: str | None = None     # whsec_..., from the webhook endpoint (or `stripe listen`)
    STRIPE_PRICE_ID: str | None = None           # optional price_...; without it the yearly price below is used
    PREMIUM_PRICE_CENTS: int = 4999              # $49.99
    PREMIUM_INTERVAL: Literal["month", "year"] = "year"
    FRONTEND_URL: str = "http://localhost:5500"  # where Stripe sends people back after paying

    # Survey reminder emails (Brevo, https://www.brevo.com). Without EMAIL_API_KEY no email is sent.
    # EMAIL_FROM_ADDRESS must be a sender verified in Brevo (Senders, Domains & Dedicated IPs > Senders).
    EMAIL_API_KEY: str | None = None
    EMAIL_FROM_ADDRESS: str | None = None
    EMAIL_FROM_NAME: str = "Candorify"
    # The daily GitHub Actions job sends this in the X-Cron-Secret header to POST /api/internal/send-reminders.
    INTERNAL_CRON_SECRET: str | None = None
    REMINDER_INTERVAL_DAYS: int = 7     # first reminder this many days after the survey, then every this many days
    REMINDER_MAX: int = 3               # at most this many reminders per check

    # Public results page: numbers are recomputed at most this often (submitting a survey refreshes them at once).
    STATS_CACHE_SECONDS: int = 60
    EARLY_RESULTS_MIN: int = 10         # below this many completed answers the page says "Early results"


    # Premium features (Compare to Medicare, "Write it in my own words") are for Premium accounts.
    # true = everyone gets them, e.g. for a class demo. The Pricing page still lists them as Premium.
    PREMIUM_FOR_EVERYONE: bool = False

    # Google sign-in (Google Cloud Console > APIs & Services > Credentials > OAuth client ID, type "Web application").
    # Without both values the "Continue with Google" button says Google sign-in isn't available.
    GOOGLE_CLIENT_ID: str | None = None
    GOOGLE_CLIENT_SECRET: str | None = None

    # Interactive API docs at /docs. Default: on in development, off in production.
    DOCS_ENABLED: bool | None = None

    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    @field_validator("DATABASE_URL")
    @classmethod
    def _use_psycopg_driver(cls, v: str) -> str:
        # Hosts (Render, Neon, Heroku...) hand out postgres:// or postgresql:// URLs; SQLAlchemy needs the driver name.
        for prefix in ("postgres://", "postgresql://"):
            if v.startswith(prefix):
                return "postgresql+psycopg://" + v[len(prefix):]
        return v

    @model_validator(mode="after")
    def _safe_production_settings(self):
        if self.RETENTION_DAYS < 1:
            raise ValueError("RETENTION_DAYS must be at least 1")
        if self.SESSION_HOURS < 1 or self.REMEMBER_ME_DAYS < 1:
            raise ValueError("SESSION_HOURS and REMEMBER_ME_DAYS must be at least 1")
        if self.REMINDER_INTERVAL_DAYS < 1 or self.REMINDER_MAX < 0 or self.STATS_CACHE_SECONDS < 0:
            raise ValueError("REMINDER_INTERVAL_DAYS must be at least 1; REMINDER_MAX and STATS_CACHE_SECONDS can't be negative")
        if self.ENV == "production":
            if self.JWT_SECRET in DEV_SECRET_PLACEHOLDERS or len(self.JWT_SECRET) < 32:
                raise ValueError("In production JWT_SECRET must be a random string of at least 32 characters")
            if self.DATABASE_URL.startswith("sqlite"):
                raise ValueError("In production DATABASE_URL must point to PostgreSQL (SQLite data is lost on redeploy)")
            if self.STRIPE_SECRET_KEY and self.STRIPE_SECRET_KEY.startswith("sk_") and not self.STRIPE_WEBHOOK_SECRET:
                raise ValueError("In production STRIPE_WEBHOOK_SECRET is required when Stripe is turned on")
            if self.EMAIL_API_KEY and not self.EMAIL_FROM_ADDRESS:
                raise ValueError("In production EMAIL_FROM_ADDRESS is required when EMAIL_API_KEY is set")
            if self.INTERNAL_CRON_SECRET is not None and len(self.INTERNAL_CRON_SECRET) < 24:
                raise ValueError("In production INTERNAL_CRON_SECRET must be a random string of at least 24 characters")
            if any(o == "*" for o in self.CORS_ORIGINS):
                raise ValueError("In production CORS_ORIGINS must list the real frontend origins, not '*'")
        return self

    @property
    def docs_enabled(self) -> bool:
        return self.DOCS_ENABLED if self.DOCS_ENABLED is not None else self.ENV != "production"


settings = Settings()