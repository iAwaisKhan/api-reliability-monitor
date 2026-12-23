from datetime import datetime, timedelta, timezone
from uuid import UUID

from sqlalchemy import case, func, select
from sqlalchemy.orm import Session

from .models import Check

WINDOW_DAYS = {"24h": 1, "7d": 7, "30d": 30}


def window_start(window: str, now: datetime | None = None) -> datetime:
    return (now or datetime.now(timezone.utc)) - timedelta(days=WINDOW_DAYS[window])


def percentile(values: list[int], fraction: float) -> int | None:
    if not values:
        return None
    ordered = sorted(values)
    position = (len(ordered) - 1) * fraction
    lower = int(position)
    upper = min(lower + 1, len(ordered) - 1)
    return round(ordered[lower] + (ordered[upper] - ordered[lower]) * (position - lower))


def calculate_metrics(checks: list[Check], window: str, latest_state: str, checker_stale: bool) -> dict:
    completed = len(checks)
    successes = sum(check.success for check in checks)
    durations = [check.duration_ms for check in checks if check.success and check.duration_ms is not None]
    return {
        "window": window,
        "completed_checks": completed,
        "successful_checks": successes,
        "failure_count": completed - successes,
        "uptime_percent": round(successes * 100 / completed, 2) if completed else None,
        "latency_p50_ms": percentile(durations, 0.5),
        "latency_p95_ms": percentile(durations, 0.95),
        "latest_state": latest_state,
        "checker_stale": checker_stale,
    }


def query_metrics(db: Session, monitor_id: UUID, window: str, latest_state: str, checker_stale: bool) -> dict:
    """Aggregate in the database; only SQLite test runs read duration values into Python."""
    filters = (Check.monitor_id == monitor_id, Check.checked_at >= window_start(window))
    completed, successes = db.execute(select(
        func.count(Check.id),
        func.coalesce(func.sum(case((Check.success.is_(True), 1), else_=0)), 0),
    ).where(*filters)).one()
    latency_filters = (*filters, Check.success.is_(True), Check.duration_ms.is_not(None))
    if db.get_bind().dialect.name == "postgresql":
        p50, p95 = db.execute(select(
            func.percentile_cont(0.5).within_group(Check.duration_ms),
            func.percentile_cont(0.95).within_group(Check.duration_ms),
        ).where(*latency_filters)).one()
        p50 = round(p50) if p50 is not None else None
        p95 = round(p95) if p95 is not None else None
    else:
        durations = db.scalars(select(Check.duration_ms).where(*latency_filters)).all()
        p50, p95 = percentile(durations, 0.5), percentile(durations, 0.95)
    return {
        "window": window,
        "completed_checks": completed,
        "successful_checks": successes,
        "failure_count": completed - successes,
        "uptime_percent": round(successes * 100 / completed, 2) if completed else None,
        "latency_p50_ms": p50,
        "latency_p95_ms": p95,
        "latest_state": latest_state,
        "checker_stale": checker_stale,
    }
