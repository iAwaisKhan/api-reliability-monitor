import os
import unittest
import uuid
from datetime import datetime, timedelta, timezone

os.environ.setdefault("SESSION_SECRET", "test-only-secret-with-more-than-thirty-two-characters")
os.environ.setdefault("APP_ORIGIN", "http://localhost:5173")
os.environ.setdefault("COOKIE_SECURE", "false")

from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.auth import hash_password
from app.db import Base, get_db
from app.main import app
from app.models import Check, Incident, Monitor, Notification, User, WorkerHeartbeat


class IncidentApiTests(unittest.TestCase):
    def setUp(self):
        self.engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
        Base.metadata.create_all(self.engine)
        self.factory = sessionmaker(self.engine, expire_on_commit=False)

        def override_db():
            with self.factory() as db:
                yield db

        app.dependency_overrides[get_db] = override_db
        self.now = datetime.now(timezone.utc)
        with self.factory() as db:
            user_id, monitor_id, incident_id = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
            db.add(User(id=user_id, email="admin@example.com", password_hash=hash_password("correct horse battery staple")))
            db.add(Monitor(id=monitor_id, owner_id=user_id, name="Demo", url="https://example.org/health",
                           expected_status=200, interval_seconds=60, timeout_seconds=5, enabled=True,
                           next_run_at=self.now + timedelta(minutes=1)))
            db.add(Incident(id=incident_id, monitor_id=monitor_id, started_at=self.now - timedelta(minutes=5),
                            detected_at=self.now - timedelta(minutes=3), recovered_at=self.now - timedelta(minutes=1),
                            recovery_confirmed_at=self.now, state="CLOSED", closure_reason="RECOVERED"))
            db.add(Notification(incident_id=incident_id, event_type="DOWN", delivery_state="SENT", attempts=1,
                                sent_at=self.now - timedelta(minutes=3)))
            db.add(Notification(incident_id=incident_id, event_type="RECOVERED", delivery_state="FAILED", attempts=1,
                                next_attempt_at=self.now + timedelta(seconds=30), error_summary="SMTP server unavailable"))
            db.commit()
        self.monitor_id = monitor_id
        self.client = TestClient(app)
        self.origin = {"Origin": "http://localhost:5173"}

    def tearDown(self):
        self.client.close()
        app.dependency_overrides.clear()
        self.engine.dispose()

    def login(self):
        response = self.client.post("/api/auth/login", json={"email": "admin@example.com", "password": "correct horse battery staple"}, headers=self.origin)
        self.assertEqual(response.status_code, 204)

    def test_incident_history_and_delivery_status_are_private(self):
        path = f"/api/monitors/{self.monitor_id}/incidents"
        self.assertEqual(self.client.get(path).status_code, 401)
        self.login()
        page = self.client.get(path, params={"page_size": 1}).json()
        self.assertEqual(page["total"], 1)
        incident = page["items"][0]
        self.assertEqual(incident["duration_ms"], 240000)
        self.assertEqual({event["event_type"]: event["delivery_state"] for event in incident["notifications"]},
                         {"DOWN": "SENT", "RECOVERED": "FAILED"})
        self.assertEqual(self.client.get(path, params={"page_size": 101}).status_code, 422)
        self.assertEqual(self.client.get(f"/api/monitors/{uuid.uuid4()}/incidents").status_code, 404)

    def test_check_now_queues_without_http_and_enforces_conflicts(self):
        path = f"/api/monitors/{self.monitor_id}/check-now"
        self.login()
        self.assertEqual(self.client.post(path).status_code, 403)
        self.assertEqual(self.client.post(path, headers=self.origin).status_code, 202)
        with self.factory() as db:
            self.assertEqual(db.query(Check).count(), 0)
        self.assertEqual(self.client.post(path, headers=self.origin).status_code, 409)
        with self.factory() as db:
            monitor = db.get(Monitor, self.monitor_id)
            monitor.last_check_requested_at = datetime.now(timezone.utc) - timedelta(seconds=1)
            monitor.last_checked_at = datetime.now(timezone.utc)
            monitor.next_run_at = datetime.now(timezone.utc) + timedelta(minutes=1)
            db.commit()
        self.assertEqual(self.client.post(path, headers=self.origin).status_code, 429)
        with self.factory() as db:
            monitor = db.get(Monitor, self.monitor_id)
            monitor.enabled = False
            db.commit()
        self.assertEqual(self.client.post(path, headers=self.origin).status_code, 409)

    def test_dispatcher_heartbeat_is_reported(self):
        self.login()
        self.assertTrue(self.client.get("/api/system/health").json()["dispatcher_stale"])
        with self.factory() as db:
            db.add(WorkerHeartbeat(worker_name="dispatcher", last_seen_at=datetime.now(timezone.utc), version="0.3"))
            db.commit()
        self.assertFalse(self.client.get("/api/system/health").json()["dispatcher_stale"])

    def test_overdue_check_is_reported_even_with_fresh_heartbeat(self):
        self.login()
        with self.factory() as db:
            monitor = db.get(Monitor, self.monitor_id)
            monitor.next_run_at = datetime.now(timezone.utc) - timedelta(seconds=30)
            db.add(WorkerHeartbeat(worker_name="checker", last_seen_at=datetime.now(timezone.utc), version="0.2"))
            db.commit()
        health = self.client.get("/api/system/health").json()
        self.assertFalse(health["checker_stale"])
        self.assertEqual(health["overdue_checks"], 1)


if __name__ == "__main__":
    unittest.main()
