"""Deliver incident notifications from the transactional outbox."""

import logging
import smtplib
import ssl
import time
import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from email.message import EmailMessage

from sqlalchemy import and_, case, or_, select
from sqlalchemy.orm import Session, aliased

from .config import Settings, get_settings
from .db import get_session_factory
from .models import Incident, Monitor, Notification, User, WorkerHeartbeat

POLL_SECONDS = 5
LEASE_SECONDS = 60
log = logging.getLogger(__name__)


@dataclass(frozen=True)
class DeliveryJob:
    notification_id: uuid.UUID
    attempt: int
    event_type: str
    incident_id: uuid.UUID
    monitor_name: str
    recipient: str
    started_at: datetime
    detected_at: datetime
    recovered_at: datetime | None
    recovery_confirmed_at: datetime | None


def as_utc(value: datetime) -> datetime:
    return value.replace(tzinfo=timezone.utc) if value.tzinfo is None else value.astimezone(timezone.utc)


def format_time(value: datetime) -> str:
    return as_utc(value).isoformat().replace("+00:00", "Z")


def retry_delay_seconds(attempt: int) -> int:
    return min(30 * 2 ** (attempt - 1), 3600)


def heartbeat(db: Session, now: datetime) -> None:
    row = db.get(WorkerHeartbeat, "dispatcher")
    if row is None:
        db.add(WorkerHeartbeat(worker_name="dispatcher", last_seen_at=now, version="0.3"))
    else:
        row.last_seen_at = now
        row.version = "0.3"
    db.commit()


def claim_one(db: Session, now: datetime) -> DeliveryJob | None:
    due = or_(Notification.next_attempt_at.is_(None), Notification.next_attempt_at <= now)
    candidate = or_(
        and_(Notification.delivery_state.in_(("PENDING", "FAILED")), due),
        and_(Notification.delivery_state == "SENDING", Notification.next_attempt_at <= now),
    )
    down_event = aliased(Notification)
    unsent_down = select(down_event.id).where(
        down_event.incident_id == Notification.incident_id,
        down_event.event_type == "DOWN",
        down_event.delivery_state != "SENT",
    ).exists()
    row = db.scalar(
        select(Notification).join(Incident, Notification.incident_id == Incident.id)
        .where(candidate, or_(Notification.event_type != "RECOVERED", ~unsent_down))
        .order_by(Incident.detected_at, case((Notification.event_type == "DOWN", 0), else_=1), Notification.id)
        .limit(1).with_for_update(of=Notification, skip_locked=True)
    )
    if row is None:
        return None
    incident = db.get(Incident, row.incident_id)
    monitor = db.get(Monitor, incident.monitor_id)
    owner = db.get(User, monitor.owner_id)
    row.delivery_state = "SENDING"
    row.attempts += 1
    row.next_attempt_at = now + timedelta(seconds=LEASE_SECONDS)
    job = DeliveryJob(
        row.id, row.attempts, row.event_type, incident.id, monitor.name, owner.email,
        incident.started_at, incident.detected_at, incident.recovered_at,
        incident.recovery_confirmed_at,
    )
    db.commit()
    return job


def build_message(job: DeliveryJob, settings: Settings) -> EmailMessage:
    name = " ".join("".join(ch if ch.isprintable() else " " for ch in job.monitor_name).split())
    if not name:
        name = "Monitor"
    if any(ch in job.recipient for ch in "\r\n") or "@" not in job.recipient:
        raise ValueError("Invalid administrator email")
    message = EmailMessage()
    message["From"] = settings.smtp_from
    message["To"] = job.recipient
    message["Subject"] = f"[API Reliability Monitor] {job.event_type}: {name}"
    message["Message-ID"] = f"<{job.notification_id}@api-reliability-monitor.local>"
    lines = [
        f"Monitor: {name}",
        f"State: {'DOWN' if job.event_type == 'DOWN' else 'RECOVERED'}",
        f"Incident ID: {job.incident_id}",
        f"Started: {format_time(job.started_at)}",
        f"Detected: {format_time(job.detected_at)}",
    ]
    if job.event_type == "RECOVERED" and job.recovered_at and job.recovery_confirmed_at:
        duration = max(0, round((as_utc(job.recovered_at) - as_utc(job.started_at)).total_seconds()))
        lines.extend((
            f"Recovered: {format_time(job.recovered_at)}",
            f"Recovery confirmed: {format_time(job.recovery_confirmed_at)}",
            f"Incident duration: {duration} seconds",
        ))
    lines.append(f"Dashboard: {settings.app_origin}/")
    message.set_content("\n".join(lines) + "\n")
    return message


def send_email(job: DeliveryJob, settings: Settings) -> None:
    message = build_message(job, settings)
    with smtplib.SMTP(settings.smtp_host, settings.smtp_port, timeout=settings.smtp_timeout_seconds) as smtp:
        smtp.ehlo()
        if settings.smtp_starttls:
            smtp.starttls(context=ssl.create_default_context())
            smtp.ehlo()
        if settings.smtp_username:
            smtp.login(settings.smtp_username, settings.smtp_password)
        refused = smtp.send_message(message, from_addr=settings.smtp_from, to_addrs=[job.recipient])
        if refused:
            raise smtplib.SMTPRecipientsRefused(refused)


def safe_delivery_error(exc: Exception) -> str:
    if isinstance(exc, smtplib.SMTPAuthenticationError):
        return "SMTP authentication failed"
    if isinstance(exc, smtplib.SMTPRecipientsRefused):
        return "SMTP recipient rejected"
    if isinstance(exc, (OSError, TimeoutError, smtplib.SMTPConnectError)):
        return "SMTP server unavailable"
    if isinstance(exc, ValueError):
        return "Email configuration invalid"
    return "SMTP delivery failed"


def finish_delivery(db: Session, job: DeliveryJob, now: datetime, error: str | None = None) -> bool:
    row = db.scalar(select(Notification).where(Notification.id == job.notification_id).with_for_update())
    if row is None or row.delivery_state != "SENDING" or row.attempts != job.attempt:
        return False  # A newer claim owns the event or it was deleted.
    if error is None:
        row.delivery_state = "SENT"
        row.sent_at = now
        row.next_attempt_at = None
        row.error_summary = None
    else:
        row.delivery_state = "FAILED"
        row.next_attempt_at = now + timedelta(seconds=retry_delay_seconds(row.attempts))
        row.error_summary = error[:200]
    db.commit()
    return True


def dispatch_once(settings: Settings | None = None) -> bool:
    settings = settings or get_settings()
    with get_session_factory()() as db:
        now = datetime.now(timezone.utc)
        heartbeat(db, now)
        job = claim_one(db, now)
    if job is None:
        return False
    try:
        send_email(job, settings)
    except (OSError, TimeoutError, smtplib.SMTPException, ValueError) as exc:
        error = safe_delivery_error(exc)
        with get_session_factory()() as db:
            finish_delivery(db, job, datetime.now(timezone.utc), error)
        log.warning("notification=%s attempt=%s delivery failed: %s", job.notification_id, job.attempt, error)
    else:
        with get_session_factory()() as db:
            finish_delivery(db, job, datetime.now(timezone.utc))
        log.info("notification=%s attempt=%s sent", job.notification_id, job.attempt)
    return True


def run_forever() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    while True:
        started = time.monotonic()
        try:
            worked = dispatch_once()
        except Exception:
            log.exception("dispatcher cycle failed; retrying")
            worked = False
        if not worked:
            time.sleep(max(0, POLL_SECONDS - (time.monotonic() - started)))


if __name__ == "__main__":
    run_forever()
