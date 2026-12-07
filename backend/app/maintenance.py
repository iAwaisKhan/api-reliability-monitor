"""Explicit operations commands; no cleanup runs automatically."""

import argparse
from datetime import datetime, timedelta, timezone

from sqlalchemy import delete, func, select
from sqlalchemy.orm import Session

from .db import get_session_factory
from .models import Check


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


def main() -> None:
    parser = argparse.ArgumentParser(description="API Reliability Monitor maintenance")
    commands = parser.add_subparsers(dest="command", required=True)
    cleanup = commands.add_parser("cleanup-checks", help="Count or remove raw checks older than the retention window")
    cleanup.add_argument("--days", type=int, default=30)
    cleanup.add_argument("--apply", action="store_true", help="Delete eligible raw checks; otherwise only count them")
    args = parser.parse_args()
    if args.days < 1:
        parser.error("--days must be at least 1")
    cutoff = datetime.now(timezone.utc) - timedelta(days=args.days)
    with get_session_factory()() as db:
        count = cleanup_checks(db, cutoff, apply=args.apply)
    action = "Deleted" if args.apply else "Would delete"
    print(f"{action} {count} raw checks before {cutoff.isoformat()}; incident and notification records retained")


if __name__ == "__main__":
    main()
