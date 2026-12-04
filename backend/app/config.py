import os
from dataclasses import dataclass


@dataclass(frozen=True)
class Settings:
    database_url: str
    session_secret: str
    app_origin: str
    cookie_secure: bool
    allow_local_demo_target: bool


def get_settings() -> Settings:
    secret = os.getenv("SESSION_SECRET", "")
    if len(secret) < 32:
        raise RuntimeError("SESSION_SECRET must contain at least 32 characters")
    return Settings(
        database_url=os.getenv("DATABASE_URL", "sqlite:///./local.db"),
        session_secret=secret,
        app_origin=os.getenv("APP_ORIGIN", "http://localhost:5173").rstrip("/"),
        cookie_secure=os.getenv("COOKIE_SECURE", "true").lower() == "true",
        allow_local_demo_target=os.getenv("ALLOW_LOCAL_DEMO_TARGET", "false").lower() == "true",
    )
