from datetime import datetime, timedelta, timezone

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
