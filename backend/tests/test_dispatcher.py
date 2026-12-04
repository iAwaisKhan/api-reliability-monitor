import os
import smtplib
import unittest
import uuid
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from unittest.mock import patch

os.environ.setdefault("SESSION_SECRET", "test-only-secret-with-more-than-thirty-two-characters")
os.environ.setdefault("APP_ORIGIN", "http://localhost:5173")
os.environ.setdefault("COOKIE_SECURE", "false")

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.config import get_settings
from app.db import Base
from app.dispatcher import LEASE_SECONDS, build_message, claim_one, dispatch_once, finish_delivery, send_email
from app.models import Incident, Monitor, Notification, User


class DispatcherTests(unittest.TestCase):
    def setUp(self):
        self.engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
        Base.metadata.create_all(self.engine)
        self.factory = sessionmaker(self.engine, expire_on_commit=False)
        self.now = datetime.now(timezone.utc)
        self.notification_id = uuid.uuid4()
        with self.factory() as db:
            user_id, monitor_id, incident_id = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
            db.add(User(id=user_id, email="admin@example.com", password_hash="test"))
            db.add(Monitor(id=monitor_id, owner_id=user_id, name="Demo\nAPI", url="https://example.org/health?token=private",
                           expected_status=200, interval_seconds=60, timeout_seconds=5, enabled=True))
            db.add(Incident(id=incident_id, monitor_id=monitor_id, started_at=self.now - timedelta(minutes=5),
                            detected_at=self.now - timedelta(minutes=3), recovered_at=self.now - timedelta(minutes=1),
                            recovery_confirmed_at=self.now, state="CLOSED", closure_reason="RECOVERED"))
            db.add(Notification(id=self.notification_id, incident_id=incident_id, event_type="RECOVERED",
                                delivery_state="PENDING", attempts=0))
            db.commit()

    def tearDown(self):
        self.engine.dispose()

    def test_failure_backoff_then_success_without_new_event(self):
        with self.factory() as db:
            first = claim_one(db, self.now)
            self.assertEqual(first.attempt, 1)
            self.assertEqual(db.get(Notification, self.notification_id).delivery_state, "SENDING")
        with self.factory() as db:
            self.assertTrue(finish_delivery(db, first, self.now + timedelta(seconds=1), "SMTP server unavailable"))
            row = db.get(Notification, self.notification_id)
            self.assertEqual(row.delivery_state, "FAILED")
            self.assertEqual(row.next_attempt_at, (self.now + timedelta(seconds=31)).replace(tzinfo=None))
        with self.factory() as db:
            self.assertIsNone(claim_one(db, self.now + timedelta(seconds=2)))
            second = claim_one(db, self.now + timedelta(seconds=32))
            self.assertEqual(second.attempt, 2)
            self.assertFalse(finish_delivery(db, first, self.now + timedelta(seconds=33)))
            self.assertTrue(finish_delivery(db, second, self.now + timedelta(seconds=33)))
            row = db.get(Notification, self.notification_id)
            self.assertEqual(row.delivery_state, "SENT")
            self.assertIsNotNone(row.sent_at)
            self.assertIsNone(row.next_attempt_at)
            self.assertIsNone(row.error_summary)
            self.assertIsNone(claim_one(db, self.now + timedelta(days=1)))
            self.assertEqual(db.query(Notification).count(), 1)

    def test_expired_lease_can_be_reclaimed(self):
        with self.factory() as db:
            first = claim_one(db, self.now)
            second = claim_one(db, self.now + timedelta(seconds=LEASE_SECONDS + 1))
            self.assertEqual(second.attempt, 2)
            self.assertFalse(finish_delivery(db, first, self.now + timedelta(seconds=LEASE_SECONDS + 2)))
            self.assertTrue(finish_delivery(db, second, self.now + timedelta(seconds=LEASE_SECONDS + 2)))

    def test_recovered_alert_waits_for_down_delivery(self):
        with self.factory() as db:
            recovery = db.get(Notification, self.notification_id)
            db.add(Notification(incident_id=recovery.incident_id, event_type="DOWN", delivery_state="PENDING", attempts=0))
            db.commit()
        with self.factory() as db:
            first = claim_one(db, self.now)
            self.assertEqual(first.event_type, "DOWN")
            self.assertIsNone(claim_one(db, self.now))
            self.assertTrue(finish_delivery(db, first, self.now))
            second = claim_one(db, self.now)
            self.assertEqual(second.event_type, "RECOVERED")

    def test_message_contains_incident_context_without_target_query(self):
        with self.factory() as db:
            job = claim_one(db, self.now)
        message = build_message(job, get_settings())
        self.assertIn("RECOVERED: Demo API", message["Subject"])
        self.assertIn(str(job.incident_id), message.get_content())
        self.assertIn("Incident duration: 240 seconds", message.get_content())
        self.assertIn("Dashboard: http://localhost:5173/", message.get_content())
        self.assertNotIn("token=private", message.as_string())
        self.assertNotIn("\nAPI", message["Subject"])

    def test_starttls_and_authentication_are_used_when_configured(self):
        with self.factory() as db:
            job = claim_one(db, self.now)
        settings = replace(get_settings(), smtp_starttls=True, smtp_username="user", smtp_password="secret")
        with patch("app.dispatcher.smtplib.SMTP") as smtp, patch("app.dispatcher.ssl.create_default_context") as context:
            smtp.return_value.__enter__.return_value.send_message.return_value = {}
            send_email(job, settings)
        client = smtp.return_value.__enter__.return_value
        client.starttls.assert_called_once_with(context=context.return_value)
        client.login.assert_called_once_with("user", "secret")
        self.assertEqual(client.send_message.call_count, 1)

    def test_smtp_credentials_require_starttls(self):
        with patch.dict(os.environ, {"SMTP_USERNAME": "user", "SMTP_PASSWORD": "secret", "SMTP_STARTTLS": "false"}):
            with self.assertRaisesRegex(RuntimeError, "STARTTLS"):
                get_settings()

    def test_dispatch_cycle_retries_sanitized_failure(self):
        with patch("app.dispatcher.get_session_factory", return_value=lambda: self.factory()), patch(
            "app.dispatcher.send_email", side_effect=OSError("server 10.0.0.1 refused secret")
        ):
            self.assertTrue(dispatch_once(get_settings()))
        with self.factory() as db:
            row = db.get(Notification, self.notification_id)
            self.assertEqual(row.delivery_state, "FAILED")
            self.assertEqual(row.error_summary, "SMTP server unavailable")
            row.next_attempt_at = datetime.now(timezone.utc) - timedelta(seconds=1)
            db.commit()
        with patch("app.dispatcher.get_session_factory", return_value=lambda: self.factory()), patch("app.dispatcher.send_email"):
            self.assertTrue(dispatch_once(get_settings()))
        with self.factory() as db:
            row = db.get(Notification, self.notification_id)
            self.assertEqual((row.delivery_state, row.attempts), ("SENT", 2))


if __name__ == "__main__":
    unittest.main()
