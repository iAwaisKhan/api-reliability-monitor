import os
import unittest
import uuid
from datetime import datetime, timedelta, timezone

os.environ.setdefault("SESSION_SECRET", "test-only-secret-with-more-than-thirty-two-characters")

from sqlalchemy import create_engine, event, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.db import Base
from app.maintenance import cleanup_checks, cleanup_login_attempts
from app.models import Check, Incident, LoginAttempt, Monitor, Notification, User


class RetentionTests(unittest.TestCase):
    def setUp(self):
        self.engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
        @event.listens_for(self.engine, "connect")
        def enable_foreign_keys(connection, _record):
            connection.execute("PRAGMA foreign_keys=ON")
        Base.metadata.create_all(self.engine)
        self.factory = sessionmaker(self.engine, expire_on_commit=False)
        self.now = datetime.now(timezone.utc)
        with self.factory() as db:
            user = User(email="admin@example.com", password_hash="test")
            db.add(user)
            db.flush()
            monitor = Monitor(owner_id=user.id, name="Demo", url="https://example.org", expected_status=200,
                              interval_seconds=60, timeout_seconds=5, enabled=True)
            db.add(monitor)
            db.flush()
            old = Check(monitor_id=monitor.id, checked_at=self.now - timedelta(days=31), success=False,
                        duration_ms=100, http_status=500)
            recent = Check(monitor_id=monitor.id, checked_at=self.now - timedelta(days=29), success=True,
                           duration_ms=90, http_status=200)
            db.add_all((old, recent))
            db.flush()
            incident = Incident(monitor_id=monitor.id, started_at=old.checked_at,
                                detected_at=old.checked_at, recovered_at=recent.checked_at,
                                recovery_confirmed_at=recent.checked_at, trigger_check_id=old.id,
                                recovery_check_id=recent.id, state="CLOSED", closure_reason="RECOVERED")
            db.add(incident)
            db.flush()
            db.add(Notification(incident_id=incident.id, event_type="DOWN", delivery_state="SENT", attempts=1))
            db.commit()
            self.incident_id = incident.id
            self.old_id = old.id
            self.recent_id = recent.id

    def tearDown(self):
        self.engine.dispose()

    def test_dry_run_then_delete_keeps_incident_and_notification(self):
        cutoff = self.now - timedelta(days=30)
        with self.factory() as db:
            self.assertEqual(cleanup_checks(db, cutoff), 1)
        with self.factory() as db:
            self.assertIsNotNone(db.get(Check, self.old_id))
            self.assertEqual(cleanup_checks(db, cutoff, apply=True), 1)
        with self.factory() as db:
            self.assertIsNone(db.get(Check, self.old_id))
            self.assertIsNotNone(db.get(Check, self.recent_id))
            incident = db.get(Incident, self.incident_id)
            self.assertIsNone(incident.trigger_check_id)
            self.assertEqual(incident.recovery_check_id, self.recent_id)
            self.assertIsNotNone(incident.started_at)
            self.assertEqual(len(db.scalars(select(Notification)).all()), 1)
            self.assertEqual(cleanup_checks(db, cutoff, apply=True), 0)

    def test_requires_timezone_aware_cutoff(self):
        with self.factory() as db:
            with self.assertRaisesRegex(ValueError, "timezone"):
                cleanup_checks(db, datetime.now())

    def test_login_bucket_cleanup_preview_and_apply(self):
        old_key, fresh_key = "a" * 64, "b" * 64
        with self.factory() as db:
            db.add_all([
                LoginAttempt(bucket_key=old_key, attempts=3, window_started_at=self.now - timedelta(hours=25)),
                LoginAttempt(bucket_key=fresh_key, attempts=1, window_started_at=self.now - timedelta(minutes=10)),
            ])
            db.commit()
            cutoff = self.now - timedelta(hours=24)
            self.assertEqual(cleanup_login_attempts(db, cutoff), 1)
            self.assertIsNotNone(db.get(LoginAttempt, old_key))
            self.assertEqual(cleanup_login_attempts(db, cutoff, apply=True), 1)
            self.assertIsNone(db.get(LoginAttempt, old_key))
            self.assertIsNotNone(db.get(LoginAttempt, fresh_key))
            with self.assertRaisesRegex(ValueError, "timezone"):
                cleanup_login_attempts(db, datetime.now())
