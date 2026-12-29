"""Runtime settings. Every external key defaults to empty (blocked) and is never invented."""
from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parent.parent
PROJECT_ROOT = BACKEND_DIR.parent


def _env_bool(name: str, default: bool = False) -> bool:
    raw = os.getenv(name)
    if raw is None:
        return default
    return raw.strip().lower() in {"1", "true", "yes", "on"}


def _env_int(name: str, default: int) -> int:
    try:
        return int(os.getenv(name, str(default)))
    except ValueError:
        return default


def _env_float(name: str, default: float) -> float:
    try:
        return float(os.getenv(name, str(default)))
    except ValueError:
        return default


@dataclass
class Settings:
    env: str = "development"
    database_url: str = ""
    data_dir: Path = field(default_factory=lambda: BACKEND_DIR / "data")
    jwt_secret: str = "dev-only-change-me"
    access_token_minutes: int = 60
    allow_origins: list[str] = field(default_factory=lambda: ["http://127.0.0.1:4173", "http://localhost:4173"])
    feature_flags: dict[str, bool] = field(default_factory=dict)
    keys: dict[str, str] = field(default_factory=dict)
    email_from: str = "no-reply@aghighgold.webexir.net"
    gold_fixture: dict = field(default_factory=dict)
    otp_ttl_seconds: int = 120
    otp_max_attempts: int = 5
    max_upload_bytes: int = 5 * 1024 * 1024
    vto_retention_hours: int = 24
    dev_otp_echo: bool = True
    login_max_attempts: int = 5
    login_window_seconds: int = 900
    gateway_quota_per_minute: int = 60
    circuit_breaker_threshold: int = 5
    circuit_breaker_reset_seconds: int = 60
    whatsapp_number: str = "989135504611"
    public_site_url: str = "https://aghighgold.webexir.net"

    @classmethod
    def from_env(cls) -> "Settings":
        data_dir = Path(os.getenv("AGG_DATA_DIR", str(BACKEND_DIR / "data")))
        db_path = data_dir / "aghighgold.db"
        flags = {
            "viewer3d": _env_bool("FEATURE_VIEWER3D", False),
            "virtualTryOn": _env_bool("FEATURE_VIRTUAL_TRYON", True),
            "aiSearch": _env_bool("FEATURE_AI_SEARCH", False),
            "aiAssistant": _env_bool("FEATURE_AI_ASSISTANT", False),
            "aiDesignStudio": _env_bool("FEATURE_AI_DESIGN_STUDIO", False),
            "salesPhaseCheckoutGateway": _env_bool("FEATURE_SALES_CHECKOUT_GATEWAY", False),
            "googleAuth": _env_bool("FEATURE_GOOGLE_AUTH", False),
            "socialPublishing": _env_bool("FEATURE_SOCIAL_PUBLISHING", False),
            "otpLogin": _env_bool("FEATURE_OTP_LOGIN", True),
            "socialPublishing": _env_bool("FEATURE_SOCIAL_PUBLISHING", False),
            "analyticsHooks": _env_bool("FEATURE_ANALYTICS_HOOKS", True),
            "indexing": _env_bool("ALLOW_INDEXING", False),
        }
        keys = {
            "sms": os.getenv("SMS_API_KEY", ""),
            "smtp_host": os.getenv("SMTP_HOST", ""),
            "smtp_user": os.getenv("SMTP_USER", ""),
            "smtp_pass": os.getenv("SMTP_PASS", ""),
            "payment": os.getenv("PAYMENT_MERCHANT_KEY", ""),
            "ai": os.getenv("AI_API_KEY", ""),
            "google_client_id": os.getenv("GOOGLE_CLIENT_ID", ""),
            "google_client_secret": os.getenv("GOOGLE_CLIENT_SECRET", ""),
            "social": os.getenv("SOCIAL_PUBLISH_API_KEY", ""),
        }
        gold = {
            "ratePerGramIRT": _env_float("GOLD_RATE_PER_GRAM_IRT", 9_850_000),
            "purity": 750,
            "makingChargePct": _env_float("GOLD_MAKING_PCT", 12),
            "taxPct": _env_float("GOLD_TAX_PCT", 9),
            "rateTimestamp": os.getenv("GOLD_RATE_TIMESTAMP", "2026-12-25T08:30:00+03:30"),
            "currency": "IRT",
            "source": "local-fixture",
        }
        return cls(
            env=os.getenv("ENV", "development"),
            database_url=os.getenv("DATABASE_URL", f"sqlite:///{db_path.as_posix()}"),
            data_dir=data_dir,
            jwt_secret=os.getenv("JWT_SECRET", "dev-only-change-me"),
            access_token_minutes=_env_int("ACCESS_TOKEN_MINUTES", 60),
            allow_origins=[o.strip() for o in os.getenv("ALLOW_ORIGINS", "http://127.0.0.1:4173,http://localhost:4173").split(",") if o.strip()],
            feature_flags=flags,
            keys=keys,
            email_from=os.getenv("EMAIL_FROM", "no-reply@aghighgold.webexir.net"),
            gold_fixture=gold,
            otp_ttl_seconds=_env_int("OTP_TTL_SECONDS", 120),
            otp_max_attempts=_env_int("OTP_MAX_ATTEMPTS", 5),
            max_upload_bytes=_env_int("MAX_UPLOAD_BYTES", 5 * 1024 * 1024),
            vto_retention_hours=_env_int("VTO_RETENTION_HOURS", 24),
            dev_otp_echo=_env_bool("DEV_OTP_ECHO", True),
            gateway_quota_per_minute=_env_int("GATEWAY_QUOTA_PER_MINUTE", 60),
            whatsapp_number=os.getenv("WHATSAPP_NUMBER", "989135504611"),
            public_site_url=os.getenv("PUBLIC_SITE_URL", "https://aghighgold.webexir.net"),
        )

    def key_present(self, name: str) -> bool:
        if name == "smtp":
            return bool(self.keys.get("smtp_host") and self.keys.get("smtp_user") and self.keys.get("smtp_pass"))
        return bool(self.keys.get(name))

    def missing_keys(self) -> list[str]:
        required = ["sms", "smtp", "payment", "ai", "google", "social"]
        missing = []
        for name in required:
            if name == "google":
                if not (self.keys.get("google_client_id") and self.keys.get("google_client_secret")):
                    missing.append(name)
            elif not self.key_present(name):
                missing.append(name)
        return missing

    def integration_status(self) -> dict:
        return {
            "sms": {"configured": self.key_present("sms"), "requiredEnv": "SMS_API_KEY"},
            "email": {"configured": self.key_present("smtp"), "sender": self.email_from, "requiredEnv": "SMTP_HOST/SMTP_USER/SMTP_PASS"},
            "payment": {"configured": self.key_present("payment"), "requiredEnv": "PAYMENT_MERCHANT_KEY"},
            "ai": {"configured": self.key_present("ai"), "requiredEnv": "AI_API_KEY"},
            "google": {"configured": self.key_present("google_client_id") and self.key_present("google_client_secret"), "requiredEnv": "GOOGLE_CLIENT_ID/GOOGLE_CLIENT_SECRET"},
            "social": {"configured": self.key_present("social"), "requiredEnv": "SOCIAL_PUBLISH_API_KEY"},
        }
