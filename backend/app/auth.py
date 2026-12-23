import base64
import hashlib
import hmac
import secrets
import time
import uuid
from datetime import datetime, timedelta, timezone

from fastapi import Depends, HTTPException, Request, Response, status
from sqlalchemy import case, delete
from sqlalchemy.dialects.postgresql import insert as postgres_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.orm import Session

from .config import get_settings
from .db import get_db
from .models import LoginAttempt, User

COOKIE_NAME = "arm_session"
SESSION_SECONDS = 12 * 60 * 60
LOGIN_WINDOW = timedelta(minutes=15)
LOGIN_LIMITS = {"ip": 20, "pair": 5}


def _b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def _unb64(data: str) -> bytes:
    return base64.urlsafe_b64decode(data + "=" * (-len(data) % 4))


def hash_password(password: str) -> str:
    if len(password) < 12:
        raise ValueError("Password must contain at least 12 characters")
    salt = secrets.token_bytes(16)
    digest = hashlib.scrypt(password.encode(), salt=salt, n=2**14, r=8, p=1)
    return f"scrypt$16384${_b64(salt)}${_b64(digest)}"


def verify_password(password: str, stored: str) -> bool:
    try:
        algorithm, rounds, salt, expected = stored.split("$")
        if algorithm != "scrypt" or rounds != "16384":
            return False
        actual = hashlib.scrypt(password.encode(), salt=_unb64(salt), n=2**14, r=8, p=1)
        return hmac.compare_digest(actual, _unb64(expected))
    except (ValueError, TypeError):
        return False


def _login_buckets(client_ip: str, email: str) -> dict[str, int]:
    secret = get_settings().session_secret.encode()
    values = {"ip": client_ip, "pair": f"{client_ip}:{email}"}
    return {
        hmac.new(secret, f"{scope}:{value}".encode(), hashlib.sha256).hexdigest(): LOGIN_LIMITS[scope]
        for scope, value in values.items()
    }


def reserve_login_attempt(db: Session, client_ip: str, email: str) -> None:
    """Atomically count an attempt before password hashing, across API processes."""
    now = datetime.now(timezone.utc)
    cutoff = now - LOGIN_WINDOW
    dialect = db.get_bind().dialect.name
    if dialect not in {"postgresql", "sqlite"}:
        raise RuntimeError("Login rate limiting requires PostgreSQL or SQLite")
    insert = postgres_insert if dialect == "postgresql" else sqlite_insert
    blocked_until = None
    for key, limit in _login_buckets(client_ip, email).items():
        expired = LoginAttempt.window_started_at <= cutoff
        statement = insert(LoginAttempt).values(bucket_key=key, attempts=1, window_started_at=now)
        attempts, started = db.execute(statement.on_conflict_do_update(
            index_elements=[LoginAttempt.bucket_key],
            set_={
                "attempts": case((expired, 1), else_=LoginAttempt.attempts + 1),
                "window_started_at": case((expired, now), else_=LoginAttempt.window_started_at),
            },
        ).returning(LoginAttempt.attempts, LoginAttempt.window_started_at)).one()
        if attempts > limit:
            if started.tzinfo is None:
                started = started.replace(tzinfo=timezone.utc)
            until = started + LOGIN_WINDOW
            blocked_until = max(blocked_until, until) if blocked_until else until
    db.commit()
    if blocked_until:
        retry_after = max(1, int((blocked_until - now).total_seconds()) + 1)
        raise HTTPException(
            status_code=429, detail="Too many sign-in attempts. Try again later.",
            headers={"Retry-After": str(retry_after)},
        )


def clear_login_failures(db: Session, client_ip: str, email: str) -> None:
    db.execute(delete(LoginAttempt).where(LoginAttempt.bucket_key.in_(_login_buckets(client_ip, email))))
    db.commit()


def create_session_token(user: User) -> str:
    payload = f"{user.id}:{int(time.time()) + SESSION_SECONDS}:{user.session_version}:{secrets.token_urlsafe(12)}"
    encoded = _b64(payload.encode())
    signature = hmac.new(get_settings().session_secret.encode(), encoded.encode(), hashlib.sha256).digest()
    return f"{encoded}.{_b64(signature)}"


def read_session_token(token: str) -> tuple[uuid.UUID, int] | None:
    try:
        encoded, signature = token.split(".", 1)
        expected = hmac.new(get_settings().session_secret.encode(), encoded.encode(), hashlib.sha256).digest()
        if not hmac.compare_digest(expected, _unb64(signature)):
            return None
        user_id, expiry, version, _nonce = _unb64(encoded).decode().split(":", 3)
        if int(expiry) <= int(time.time()):
            return None
        return uuid.UUID(user_id), int(version)
    except (ValueError, UnicodeDecodeError):
        return None


def set_session_cookie(response: Response, user: User) -> None:
    settings = get_settings()
    response.set_cookie(
        COOKIE_NAME,
        create_session_token(user),
        max_age=SESSION_SECONDS,
        httponly=True,
        secure=settings.cookie_secure,
        samesite="lax",
        path="/",
    )


def require_origin(request: Request) -> None:
    if request.headers.get("origin", "").rstrip("/") != get_settings().app_origin:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Request origin is not allowed")


def current_user(request: Request, db: Session = Depends(get_db)) -> User:
    token = request.cookies.get(COOKIE_NAME, "")
    parsed = read_session_token(token) if token else None
    if not parsed:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Sign in required")
    user_id, version = parsed
    user = db.get(User, user_id)
    if user is None or user.session_version != version:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Sign in required")
    return user
