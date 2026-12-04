import os
from dataclasses import dataclass


@dataclass(frozen=True)
class Settings:
    database_url: str
    session_secret: str
    app_origin: str
    cookie_secure: bool
    allow_local_demo_target: bool
    smtp_host: str
    smtp_port: int
    smtp_starttls: bool
    smtp_username: str
    smtp_password: str
    smtp_from: str
    smtp_timeout_seconds: float


def get_settings() -> Settings:
    secret = os.getenv("SESSION_SECRET", "")
    if len(secret) < 32:
        raise RuntimeError("SESSION_SECRET must contain at least 32 characters")
    smtp_username = os.getenv("SMTP_USERNAME", "")
    smtp_password = os.getenv("SMTP_PASSWORD", "")
    smtp_starttls = os.getenv("SMTP_STARTTLS", "false").lower() == "true"
    if (smtp_username or smtp_password) and not smtp_starttls:
        raise RuntimeError("SMTP credentials require SMTP_STARTTLS=true")
    return Settings(
        database_url=os.getenv("DATABASE_URL", "sqlite:///./local.db"),
        session_secret=secret,
        app_origin=os.getenv("APP_ORIGIN", "http://localhost:5174").rstrip("/"),
        cookie_secure=os.getenv("COOKIE_SECURE", "true").lower() == "true",
        allow_local_demo_target=os.getenv("ALLOW_LOCAL_DEMO_TARGET", "false").lower() == "true",
        smtp_host=os.getenv("SMTP_HOST", "mailpit"),
        smtp_port=int(os.getenv("SMTP_PORT", "1025")),
        smtp_starttls=smtp_starttls,
        smtp_username=smtp_username,
        smtp_password=smtp_password,
        smtp_from=os.getenv("SMTP_FROM", "monitor@local.test"),
        smtp_timeout_seconds=float(os.getenv("SMTP_TIMEOUT_SECONDS", "10")),
    )
