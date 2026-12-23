"""Explicit operations commands; no cleanup runs automatically."""

import argparse
from datetime import datetime, timedelta, timezone

from sqlalchemy import delete, func, select
from sqlalchemy.orm import Session

from .db import get_session_factory
from .models import Check, LoginAttempt


def cleanup_checks(db: Session, cutoff: datetime, *, apply: bool = False) -> int:
    """Count or delete raw checks older than cutoff. Incident FKs use ON DELETE SET NULL."""
    if cutoff.tzinfo is None:
        raise ValueError("cutoff must include a timezone")
    cutoff = cutoff.astimezone(timezone.utc)
    count = db.scalar(select(func.count()).select_from(Check).where(Check.checked_at < cutoff)) or 0
    if apply and count:
        db.execute(delete(Check).where(Check.checked_at < cutoff))
        db.commit()
    return count


def cleanup_login_attempts(db: Session, cutoff: datetime, *, apply: bool = False) -> int:
    """Count or delete expired login throttle buckets."""
    if cutoff.tzinfo is None:
        raise ValueError("cutoff must include a timezone")
    cutoff = cutoff.astimezone(timezone.utc)
    count = db.scalar(select(func.count()).select_from(LoginAttempt).where(LoginAttempt.window_started_at < cutoff)) or 0
    if apply and count:
        db.execute(delete(LoginAttempt).where(LoginAttempt.window_started_at < cutoff))
        db.commit()
    return count


def main() -> None:
    parser = argparse.ArgumentParser(description="API Reliability Monitor maintenance")
    commands = parser.add_subparsers(dest="command", required=True)
    cleanup = commands.add_parser("cleanup-checks", help="Count or remove raw checks older than the retention window")
    cleanup.add_argument("--days", type=int, default=30)
    cleanup.add_argument("--apply", action="store_true", help="Delete eligible raw checks; otherwise only count them")
    login_cleanup = commands.add_parser("cleanup-login-attempts", help="Count or remove expired login throttle buckets")
    login_cleanup.add_argument("--hours", type=int, default=24)
    login_cleanup.add_argument("--apply", action="store_true", help="Delete eligible buckets; otherwise only count them")
    args = parser.parse_args()
    if args.command == "cleanup-checks" and args.days < 1:
        parser.error("--days must be at least 1")
    if args.command == "cleanup-login-attempts" and args.hours < 1:
        parser.error("--hours must be at least 1")
    cutoff = datetime.now(timezone.utc) - (timedelta(days=args.days) if args.command == "cleanup-checks" else timedelta(hours=args.hours))
    with get_session_factory()() as db:
        count = (cleanup_checks(db, cutoff, apply=args.apply) if args.command == "cleanup-checks"
                 else cleanup_login_attempts(db, cutoff, apply=args.apply))
    action = "Deleted" if args.apply else "Would delete"
    item = "raw checks" if args.command == "cleanup-checks" else "login attempt buckets"
    print(f"{action} {count} {item} before {cutoff.isoformat()}")


if __name__ == "__main__":
    main()
