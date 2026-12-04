import base64
import hashlib
import hmac
import secrets
import time
import uuid

from fastapi import Depends, HTTPException, Request, Response, status
from sqlalchemy.orm import Session

from .config import get_settings
from .db import get_db
from .models import User

COOKIE_NAME = "arm_session"
SESSION_SECONDS = 12 * 60 * 60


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
