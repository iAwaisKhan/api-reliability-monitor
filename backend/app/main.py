import uuid
from datetime import datetime, timedelta, timezone

from fastapi import Depends, FastAPI, HTTPException, Query, Request, Response, status
from fastapi.middleware.cors import CORSMiddleware
from sqlalchemy import func, select, text
from sqlalchemy.orm import Session

from .auth import COOKIE_NAME, clear_login_failures, current_user, require_origin, reserve_login_attempt, set_session_cookie, verify_password
from .config import get_settings
from .db import get_db
from .metrics import query_metrics, window_start
from .models import Check, Incident, Monitor, Notification, User, WorkerHeartbeat
from .schemas import CheckPage, IncidentPage, LoginRequest, MonitorCreate, MonitorPatch, MonitorResponse, UserResponse
from .target_url import validate_target_url

settings = get_settings()
app = FastAPI(title="API Reliability Monitor", version="0.1.0")
app.add_middleware(
    CORSMiddleware,
    allow_origins=[settings.app_origin],
    allow_credentials=True,
    allow_methods=["GET", "POST", "PATCH", "DELETE"],
    allow_headers=["Content-Type"],
)


@app.get("/healthz")
def healthz():
    return {"status": "ok"}


@app.post("/api/auth/login", status_code=204)
def login(body: LoginRequest, request: Request, response: Response, _origin: None = Depends(require_origin), db: Session = Depends(get_db)):
    email = body.email.strip().lower()
    client_ip = request.client.host if request.client else "unknown"
    reserve_login_attempt(db, client_ip, email)
    user = db.scalar(select(User).where(User.email == email))
    if user is None or not verify_password(body.password, user.password_hash):
        raise HTTPException(status_code=401, detail="Invalid email or password")
    clear_login_failures(db, client_ip, email)
    set_session_cookie(response, user)
    return Response(status_code=204, headers=response.headers)


@app.post("/api/auth/logout", status_code=204)
def logout(response: Response, _origin: None = Depends(require_origin), user: User = Depends(current_user), db: Session = Depends(get_db)):
    user.session_version += 1
    db.commit()
    response.delete_cookie(COOKIE_NAME, path="/")
    return Response(status_code=204, headers=response.headers)


@app.get("/api/me", response_model=UserResponse)
def me(user: User = Depends(current_user)):
    return user


@app.get("/api/system/health")
def system_health(_user: User = Depends(current_user), db: Session = Depends(get_db)):
    db.execute(text("SELECT 1"))
    checker = db.get(WorkerHeartbeat, "checker")
    dispatcher = db.get(WorkerHeartbeat, "dispatcher")
    overdue_cutoff = datetime.now(timezone.utc) - timedelta(seconds=12)
    overdue_checks = db.scalar(select(func.count()).select_from(Monitor).where(
        Monitor.enabled.is_(True), Monitor.next_run_at < overdue_cutoff,
    )) or 0
    return {
        "api": "ok", "database": "ok",
        "checker_stale": checker_is_stale(checker),
        "overdue_checks": overdue_checks,
        "checker_last_seen_at": checker.last_seen_at if checker else None,
        "dispatcher_stale": worker_is_stale(dispatcher, 30),
        "dispatcher_last_seen_at": dispatcher.last_seen_at if dispatcher else None,
    }


def checker_is_stale(heartbeat: WorkerHeartbeat | None) -> bool:
    return worker_is_stale(heartbeat, 12)


def worker_is_stale(heartbeat: WorkerHeartbeat | None, max_age_seconds: int) -> bool:
    if heartbeat is None:
        return True
    seen = heartbeat.last_seen_at
    if seen.tzinfo is None:  # SQLite in unit tests does not retain timezone information.
        seen = seen.replace(tzinfo=timezone.utc)
    return (datetime.now(timezone.utc) - seen).total_seconds() > max_age_seconds


@app.get("/api/monitors", response_model=list[MonitorResponse])
def list_monitors(user: User = Depends(current_user), db: Session = Depends(get_db)):
    return db.scalars(select(Monitor).where(Monitor.owner_id == user.id).order_by(Monitor.created_at.desc())).all()


@app.post("/api/monitors", response_model=MonitorResponse, status_code=201)
def create_monitor(body: MonitorCreate, _origin: None = Depends(require_origin), user: User = Depends(current_user), db: Session = Depends(get_db)):
    validate_target_url(body.url)
    monitor = Monitor(owner_id=user.id, **body.model_dump(), next_run_at=datetime.now(timezone.utc))
    db.add(monitor)
    db.commit()
    db.refresh(monitor)
    return monitor


def owned_monitor(monitor_id: uuid.UUID, user: User, db: Session) -> Monitor:
    monitor = db.get(Monitor, monitor_id)
    if monitor is None or monitor.owner_id != user.id:
        raise HTTPException(status_code=404, detail="Monitor not found")
    return monitor


@app.get("/api/monitors/{monitor_id}", response_model=MonitorResponse)
def get_monitor(monitor_id: uuid.UUID, user: User = Depends(current_user), db: Session = Depends(get_db)):
    return owned_monitor(monitor_id, user, db)


@app.get("/api/monitors/{monitor_id}/checks", response_model=CheckPage)
def list_checks(
    monitor_id: uuid.UUID,
    window: str = Query(default="24h", pattern="^(24h|7d|30d)$"),
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=25, ge=1, le=100),
    user: User = Depends(current_user),
    db: Session = Depends(get_db),
):
    owned_monitor(monitor_id, user, db)
    filters = (Check.monitor_id == monitor_id, Check.checked_at >= window_start(window))
    total = db.scalar(select(func.count()).select_from(Check).where(*filters)) or 0
    items = db.scalars(
        select(Check).where(*filters).order_by(Check.checked_at.desc(), Check.id.desc())
        .offset((page - 1) * page_size).limit(page_size)
    ).all()
    return {"items": items, "page": page, "page_size": page_size, "total": total}


@app.get("/api/monitors/{monitor_id}/metrics")
def monitor_metrics(
    monitor_id: uuid.UUID,
    window: str = Query(default="24h", pattern="^(24h|7d|30d)$"),
    user: User = Depends(current_user),
    db: Session = Depends(get_db),
):
    monitor = owned_monitor(monitor_id, user, db)
    return query_metrics(db, monitor_id, window, monitor.current_state, checker_is_stale(db.get(WorkerHeartbeat, "checker")))


@app.get("/api/monitors/{monitor_id}/incidents", response_model=IncidentPage)
def list_incidents(
    monitor_id: uuid.UUID,
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=25, ge=1, le=100),
    user: User = Depends(current_user),
    db: Session = Depends(get_db),
):
    owned_monitor(monitor_id, user, db)
    total = db.scalar(select(func.count()).select_from(Incident).where(Incident.monitor_id == monitor_id)) or 0
    incidents = db.scalars(
        select(Incident).where(Incident.monitor_id == monitor_id)
        .order_by(Incident.detected_at.desc(), Incident.id.desc())
        .offset((page - 1) * page_size).limit(page_size)
    ).all()
    by_incident = {incident.id: [] for incident in incidents}
    if by_incident:
        events = db.scalars(select(Notification).where(Notification.incident_id.in_(list(by_incident))).order_by(Notification.event_type)).all()
        for event in events:
            by_incident[event.incident_id].append(event)
    items = []
    for incident in incidents:
        started = incident.started_at
        recovered = incident.recovered_at
        if started.tzinfo is None:
            started = started.replace(tzinfo=timezone.utc)
        if recovered is not None and recovered.tzinfo is None:
            recovered = recovered.replace(tzinfo=timezone.utc)
        duration = max(0, round((recovered - started).total_seconds() * 1000)) if incident.state == "CLOSED" and recovered else None
        items.append({
            "id": incident.id, "monitor_id": incident.monitor_id,
            "started_at": incident.started_at, "detected_at": incident.detected_at,
            "recovered_at": incident.recovered_at, "recovery_confirmed_at": incident.recovery_confirmed_at,
            "duration_ms": duration, "state": incident.state,
            "closure_reason": incident.closure_reason, "notifications": by_incident[incident.id],
        })
    return {"items": items, "page": page, "page_size": page_size, "total": total}


@app.post("/api/monitors/{monitor_id}/check-now", status_code=202)
def check_now(
    monitor_id: uuid.UUID,
    _origin: None = Depends(require_origin),
    user: User = Depends(current_user),
    db: Session = Depends(get_db),
):
    monitor = db.scalar(select(Monitor).where(Monitor.id == monitor_id).with_for_update())
    if monitor is None or monitor.owner_id != user.id:
        raise HTTPException(status_code=404, detail="Monitor not found")
    if not monitor.enabled:
        raise HTTPException(status_code=409, detail="Resume this monitor before checking")
    now = datetime.now(timezone.utc)
    requested = monitor.last_check_requested_at
    checked = monitor.last_checked_at
    due = monitor.next_run_at
    if requested is not None and requested.tzinfo is None:
        requested = requested.replace(tzinfo=timezone.utc)
    if checked is not None and checked.tzinfo is None:
        checked = checked.replace(tzinfo=timezone.utc)
    if due is not None and due.tzinfo is None:
        due = due.replace(tzinfo=timezone.utc)
    if requested and (checked is None or checked < requested) and (now - requested).total_seconds() <= monitor.timeout_seconds + 5:
        raise HTTPException(status_code=409, detail="A check is already in progress")
    if due is not None and due <= now:
        raise HTTPException(status_code=409, detail="A check is already queued")
    if requested and (now - requested).total_seconds() < 10:
        raise HTTPException(status_code=429, detail="Wait 10 seconds between checks")
    monitor.next_run_at = now
    db.commit()
    return {"status": "queued", "monitor_id": monitor.id}


@app.patch("/api/monitors/{monitor_id}", response_model=MonitorResponse)
def update_monitor(monitor_id: uuid.UUID, body: MonitorPatch, _origin: None = Depends(require_origin), user: User = Depends(current_user), db: Session = Depends(get_db)):
    monitor = owned_monitor(monitor_id, user, db)
    changes = body.model_dump(exclude_unset=True)
    if not changes or any(value is None for value in changes.values()):
        raise HTTPException(status_code=422, detail="Provide at least one non-null field")
    if "url" in changes:
        validate_target_url(changes["url"])
        if changes["url"] != monitor.url:
            open_incident = db.scalar(select(Incident).where(Incident.monitor_id == monitor.id, Incident.state == "OPEN"))
            if open_incident:
                open_incident.state = "CLOSED"
                open_incident.closure_reason = "CONFIG_CHANGED"
            monitor.current_state = "UNKNOWN"
            monitor.failure_streak = 0
            monitor.success_streak = 0
            monitor.last_checked_at = None
            monitor.next_run_at = datetime.now(timezone.utc)
    if changes.get("enabled") is True and not monitor.enabled:
        monitor.next_run_at = datetime.now(timezone.utc)
    for key, value in changes.items():
        setattr(monitor, key, value)
    monitor.updated_at = datetime.now(timezone.utc)
    db.commit()
    db.refresh(monitor)
    return monitor


@app.delete("/api/monitors/{monitor_id}", status_code=204)
def delete_monitor(monitor_id: uuid.UUID, _origin: None = Depends(require_origin), user: User = Depends(current_user), db: Session = Depends(get_db)):
    monitor = owned_monitor(monitor_id, user, db)
    db.delete(monitor)
    db.commit()
    return Response(status_code=204)
