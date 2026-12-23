"""Separate scheduled checker. Run with: python -m app.checker"""

import http.client
import logging
import socket
import ssl
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

from sqlalchemy import select
from sqlalchemy.orm import Session

from .db import get_session_factory
from .models import Check, Incident, Monitor, Notification, WorkerHeartbeat
from .target_url import TargetResolutionError, UnsafeTarget, resolve_target_url

POLL_SECONDS = 5
MAX_IN_FLIGHT = 8
log = logging.getLogger(__name__)


@dataclass(frozen=True)
class CheckJob:
    monitor_id: uuid.UUID
    url: str
    expected_status: int
    timeout_seconds: int
    claimed_at: datetime


@dataclass(frozen=True)
class ProbeResult:
    checked_at: datetime
    success: bool
    duration_ms: int
    http_status: int | None = None
    error_type: str | None = None
    error_summary: str | None = None


class PinnedHTTPSConnection(http.client.HTTPSConnection):
    """Connect to a validated IP while verifying TLS against the original host."""

    def __init__(self, host: str, address: str, timeout: float):
        super().__init__(host, 443, timeout=timeout, context=ssl.create_default_context())
        self.address = address
        self.deadline = time.monotonic() + timeout

    def connect(self) -> None:
        raw = socket.create_connection((self.address, self.port), self.timeout, self.source_address)
        try:
            remaining = self.deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError("Connection timed out")
            raw.settimeout(remaining)
            self.sock = self._context.wrap_socket(raw, server_hostname=self.host)
        except BaseException:
            raw.close()
            raise


def probe(job: CheckJob) -> ProbeResult:
    started = time.monotonic()
    deadline = started + job.timeout_seconds

    def remaining() -> float:
        seconds = deadline - time.monotonic()
        if seconds <= 0:
            raise TimeoutError("Check timed out")
        return seconds

    connection = None
    status = None
    error_type = None
    error_summary = None
    try:
        target = resolve_target_url(job.url, timeout_seconds=remaining())
        if target.demo:
            connection = http.client.HTTPConnection(target.address, target.port, timeout=remaining())
        else:
            connection = PinnedHTTPSConnection(target.hostname, target.address, remaining())
        connection.request("GET", target.path, headers={"Host": target.hostname, "User-Agent": "API-Reliability-Monitor/0.2"})
        if connection.sock:
            connection.sock.settimeout(remaining())
        status = connection.getresponse().status
        remaining()
        if status != job.expected_status:
            error_type = "UNEXPECTED_STATUS"
            error_summary = f"Expected {job.expected_status}, received {status}"
    except UnsafeTarget:
        error_type, error_summary = "TARGET_BLOCKED", "Target no longer resolves only to public addresses"
    except TargetResolutionError:
        error_type, error_summary = "DNS_ERROR", "Target hostname could not be resolved"
    except (socket.timeout, TimeoutError):
        error_type, error_summary = "TIMEOUT", "Target did not respond before timeout"
    except ssl.SSLError:
        error_type, error_summary = "TLS_ERROR", "TLS connection or certificate validation failed"
    except (OSError, http.client.HTTPException):
        error_type, error_summary = "NETWORK_ERROR", "Target connection failed"
    finally:
        if connection is not None:
            connection.close()
    return ProbeResult(
        checked_at=datetime.now(timezone.utc),
        success=error_type is None,
        duration_ms=max(0, round((time.monotonic() - started) * 1000)),
        http_status=status,
        error_type=error_type,
        error_summary=error_summary,
    )


def heartbeat(db: Session, now: datetime) -> None:
    row = db.get(WorkerHeartbeat, "checker")
    if row is None:
        row = WorkerHeartbeat(worker_name="checker", last_seen_at=now, version="0.2")
        db.add(row)
    else:
        row.last_seen_at = now
        row.version = "0.2"
    db.commit()


def claim_due(db: Session, active: set[uuid.UUID], limit: int, now: datetime) -> list[CheckJob]:
    if limit <= 0:
        return []
    candidates = db.scalars(
        select(Monitor)
        .where(Monitor.enabled.is_(True), Monitor.next_run_at <= now)
        .order_by(Monitor.next_run_at, Monitor.id)
        .limit(MAX_IN_FLIGHT * 2)
        .with_for_update(skip_locked=True)
    ).all()
    jobs = []
    for monitor in candidates:
        if monitor.id in active:
            continue
        monitor.last_check_requested_at = now
        monitor.next_run_at = now + timedelta(seconds=monitor.interval_seconds)
        jobs.append(CheckJob(monitor.id, monitor.url, monitor.expected_status, monitor.timeout_seconds, now))
        if len(jobs) >= limit:
            break
    db.commit()
    return jobs


def record_result(db: Session, job: CheckJob, result: ProbeResult) -> bool:
    monitor = db.scalar(select(Monitor).where(Monitor.id == job.monitor_id).with_for_update())
    if monitor is None or not monitor.enabled:
        return False
    claimed_at = monitor.last_check_requested_at
    if claimed_at is not None and claimed_at.tzinfo is None:
        claimed_at = claimed_at.replace(tzinfo=timezone.utc)
    if (monitor.url, monitor.expected_status, monitor.timeout_seconds, claimed_at) != (
        job.url, job.expected_status, job.timeout_seconds, job.claimed_at
    ):
        return False  # An edit or a newer claim made this response obsolete.

    check = Check(
        monitor_id=monitor.id,
        checked_at=result.checked_at,
        success=result.success,
        duration_ms=result.duration_ms,
        http_status=result.http_status,
        error_type=result.error_type,
        error_summary=result.error_summary,
    )
    db.add(check)
    db.flush()

    previous_failures = monitor.failure_streak
    previous_successes = monitor.success_streak
    monitor.last_checked_at = result.checked_at
    if result.success:
        monitor.failure_streak = 0
        monitor.success_streak += 1
        if monitor.current_state == "UNKNOWN":
            monitor.current_state = "UP"
        elif monitor.current_state == "DOWN":
            incident = db.scalar(select(Incident).where(Incident.monitor_id == monitor.id, Incident.state == "OPEN"))
            if previous_successes == 0 and incident:
                incident.recovered_at = result.checked_at
            if monitor.success_streak >= 2:
                monitor.current_state = "UP"
                if incident:
                    incident.state = "CLOSED"
                    incident.recovered_at = incident.recovered_at or result.checked_at
                    incident.recovery_confirmed_at = result.checked_at
                    incident.recovery_check_id = check.id
                    incident.closure_reason = "RECOVERED"
                    db.add(Notification(incident_id=incident.id, event_type="RECOVERED", delivery_state="PENDING", attempts=0))
    else:
        monitor.success_streak = 0
        monitor.failure_streak += 1
        if monitor.current_state == "DOWN":
            incident = db.scalar(select(Incident).where(Incident.monitor_id == monitor.id, Incident.state == "OPEN"))
            if incident:
                incident.recovered_at = None
        elif previous_failures >= 2:
            previous_times = db.scalars(
                select(Check.checked_at)
                .where(Check.monitor_id == monitor.id, Check.id != check.id)
                .order_by(Check.checked_at.desc())
                .limit(2)
            ).all()
            started_at = previous_times[-1] if len(previous_times) == 2 else result.checked_at
            incident = Incident(
                monitor_id=monitor.id, started_at=started_at, detected_at=result.checked_at,
                trigger_check_id=check.id, state="OPEN"
            )
            db.add(incident)
            db.flush()
            db.add(Notification(incident_id=incident.id, event_type="DOWN", delivery_state="PENDING", attempts=0))
            monitor.current_state = "DOWN"
    db.commit()
    return True


def execute_job(job: CheckJob) -> None:
    result = probe(job)
    with get_session_factory()() as db:
        if record_result(db, job, result):
            log.info("check monitor=%s success=%s status=%s error=%s", job.monitor_id, result.success, result.http_status, result.error_type)


def run_forever() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    pending = {}
    with ThreadPoolExecutor(max_workers=MAX_IN_FLIGHT) as pool:
        while True:
            started = time.monotonic()
            for future in list(pending):
                if future.done():
                    pending.pop(future)
                    try:
                        future.result()
                    except Exception:
                        log.exception("check job failed")
            try:
                with get_session_factory()() as db:
                    now = datetime.now(timezone.utc)
                    heartbeat(db, now)
                    jobs = claim_due(db, set(pending.values()), MAX_IN_FLIGHT - len(pending), now)
                for job in jobs:
                    pending[pool.submit(execute_job, job)] = job.monitor_id
            except Exception:
                log.exception("checker poll failed; retrying")
            time.sleep(max(0, POLL_SECONDS - (time.monotonic() - started)))


if __name__ == "__main__":
    run_forever()
