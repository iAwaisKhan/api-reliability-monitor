import uuid
from datetime import datetime, timezone

from fastapi import Depends, FastAPI, HTTPException, Query, Response, status
from fastapi.middleware.cors import CORSMiddleware
from sqlalchemy import func, select, text
from sqlalchemy.orm import Session

from .auth import COOKIE_NAME, current_user, require_origin, set_session_cookie, verify_password
from .config import get_settings
from .db import get_db
from .metrics import calculate_metrics, window_start
from .models import Check, Incident, Monitor, User, WorkerHeartbeat
from .schemas import CheckPage, LoginRequest, MonitorCreate, MonitorPatch, MonitorResponse, UserResponse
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
def login(body: LoginRequest, response: Response, _origin: None = Depends(require_origin), db: Session = Depends(get_db)):
    user = db.scalar(select(User).where(User.email == body.email.strip().lower()))
    if user is None or not verify_password(body.password, user.password_hash):
        raise HTTPException(status_code=401, detail="Invalid email or password")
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
    heartbeat = db.get(WorkerHeartbeat, "checker")
    stale = checker_is_stale(heartbeat)
    return {"api": "ok", "database": "ok", "checker_stale": stale, "checker_last_seen_at": heartbeat.last_seen_at if heartbeat else None}


def checker_is_stale(heartbeat: WorkerHeartbeat | None) -> bool:
    if heartbeat is None:
        return True
    seen = heartbeat.last_seen_at
    if seen.tzinfo is None:  # SQLite in unit tests does not retain timezone information.
        seen = seen.replace(tzinfo=timezone.utc)
    return (datetime.now(timezone.utc) - seen).total_seconds() > 12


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
    checks = db.scalars(select(Check).where(Check.monitor_id == monitor_id, Check.checked_at >= window_start(window))).all()
    return calculate_metrics(checks, window, monitor.current_state, checker_is_stale(db.get(WorkerHeartbeat, "checker")))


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
