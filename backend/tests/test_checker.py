import os
import socket
import unittest
import uuid
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Thread
from unittest.mock import Mock, patch

import dns.exception
os.environ.setdefault("SESSION_SECRET", "test-only-secret-with-more-than-thirty-two-characters")
os.environ.setdefault("APP_ORIGIN", "http://localhost:5173")
os.environ.setdefault("COOKIE_SECURE", "false")
os.environ.setdefault("ALLOW_LOCAL_DEMO_TARGET", "true")

from fastapi.testclient import TestClient
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.auth import hash_password
from app.checker import CheckJob, PinnedHTTPSConnection, ProbeResult, claim_due, probe, record_result
from app.db import Base, get_db
from app.main import app
from app.models import Check, Incident, Monitor, Notification, User
from app.target_url import ResolvedTarget, UnsafeTarget, resolve_target_url


class TargetHandler(BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(500 if self.path == "/bad" else 200)
        self.end_headers()

    def log_message(self, *_args):
        pass


class ProbeTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), TargetHandler)
        cls.thread = Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()
        cls.thread.join()

    def job(self, path="/ok"):
        return CheckJob(uuid.uuid4(), "http://demo-target:8080/health", 200, 2, datetime.now(timezone.utc))

    def test_status_and_unexpected_status_are_recorded(self):
        for path, expected_success, expected_status in (("/ok", True, 200), ("/bad", False, 500)):
            target = ResolvedTarget("demo-target", "127.0.0.1", self.server.server_port, path, True)
            with patch("app.checker.resolve_target_url", return_value=target):
                result = probe(self.job())
            self.assertEqual((result.success, result.http_status), (expected_success, expected_status))
            self.assertEqual(result.error_type, None if expected_success else "UNEXPECTED_STATUS")
            self.assertGreaterEqual(result.duration_ms, 0)

    def test_dns_rebinding_to_private_address_is_blocked(self):
        answers = (["93.184.216.34"], ["127.0.0.1"])
        with patch("app.target_url.dns.resolver.resolve", side_effect=answers):
            with self.assertRaises(UnsafeTarget):
                resolve_target_url("https://example.org/health")

    def test_dns_timeout_is_classified_and_does_not_connect(self):
        with patch("app.target_url.dns.resolver.resolve", side_effect=dns.exception.Timeout), patch(
            "app.checker.PinnedHTTPSConnection"
        ) as connection:
            result = probe(CheckJob(uuid.uuid4(), "https://example.org/health", 200, 2, datetime.now(timezone.utc)))
        self.assertEqual(result.error_type, "TIMEOUT")
        connection.assert_not_called()

    def test_unsafe_target_does_not_make_network_request(self):
        with patch("app.checker.resolve_target_url", side_effect=UnsafeTarget("blocked")):
            result = probe(self.job())
        self.assertEqual(result.error_type, "TARGET_BLOCKED")
        self.assertIsNone(result.http_status)

    def test_public_https_connects_to_pinned_ip_with_original_tls_hostname(self):
        raw = Mock()
        context = Mock()
        with patch("app.checker.ssl.create_default_context", return_value=context), patch(
            "app.checker.socket.create_connection", return_value=raw
        ) as connect:
            connection = PinnedHTTPSConnection("example.org", "93.184.216.34", 5)
            connection.connect()
        self.assertEqual(connect.call_args.args[0], ("93.184.216.34", 443))
        context.wrap_socket.assert_called_once_with(raw, server_hostname="example.org")

    def test_timeout_is_classified_without_leaking_network_details(self):
        target = ResolvedTarget("demo-target", "127.0.0.1", self.server.server_port, "/health", True)
        with patch("app.checker.resolve_target_url", return_value=target), patch(
            "app.checker.http.client.HTTPConnection"
        ) as connection:
            connection.return_value.request.side_effect = socket.timeout("private network detail")
            result = probe(self.job())
        self.assertEqual(result.error_type, "TIMEOUT")
        self.assertNotIn("private network detail", result.error_summary)


class TransitionTests(unittest.TestCase):
    def setUp(self):
        self.engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
        Base.metadata.create_all(self.engine)
        self.factory = sessionmaker(self.engine, expire_on_commit=False)
        with self.factory() as db:
            user = User(email="admin@example.com", password_hash="test")
            db.add(user)
            db.flush()
            monitor = Monitor(owner_id=user.id, name="Demo", url="http://demo-target:8080/health", expected_status=200,
                              interval_seconds=60, timeout_seconds=5, enabled=True, next_run_at=datetime.now(timezone.utc))
            db.add(monitor)
            db.commit()
            self.monitor_id = monitor.id

    def tearDown(self):
        self.engine.dispose()

    def sample(self, success: bool, when: datetime):
        with self.factory() as db:
            job = claim_due(db, set(), 1, when)
        self.assertEqual(len(job), 1)
        result = ProbeResult(when + timedelta(milliseconds=100), success, 100,
                             200 if success else 500, None if success else "UNEXPECTED_STATUS",
                             None if success else "Expected 200, received 500")
        with self.factory() as db:
            self.assertTrue(record_result(db, job[0], result))

    def test_three_failures_open_one_incident_then_two_successes_close_it(self):
        start = datetime.now(timezone.utc) + timedelta(seconds=1)
        for i, success in enumerate((True, False, False, False, False, True, False, True, True)):
            self.sample(success, start + timedelta(seconds=61 * i))
            with self.factory() as db:
                monitor = db.get(Monitor, self.monitor_id)
                if i == 0:
                    self.assertEqual(monitor.current_state, "UP")
                if i == 2:
                    self.assertEqual(monitor.current_state, "UP")
                if i == 3:
                    self.assertEqual(monitor.current_state, "DOWN")
                if i == 5:
                    self.assertEqual(monitor.current_state, "DOWN")
                if i == 8:
                    self.assertEqual(monitor.current_state, "UP")
        with self.factory() as db:
            incidents = db.scalars(select(Incident)).all()
            events = db.scalars(select(Notification).order_by(Notification.event_type)).all()
            self.assertEqual(len(db.scalars(select(Check)).all()), 9)
            self.assertEqual(len(incidents), 1)
            self.assertEqual(incidents[0].state, "CLOSED")
            self.assertEqual(incidents[0].started_at, (start + timedelta(seconds=61, milliseconds=100)).replace(tzinfo=None))
            self.assertEqual(incidents[0].recovered_at, (start + timedelta(seconds=61 * 7, milliseconds=100)).replace(tzinfo=None))
            self.assertEqual(incidents[0].recovery_confirmed_at, (start + timedelta(seconds=61 * 8, milliseconds=100)).replace(tzinfo=None))
            self.assertEqual(incidents[0].closure_reason, "RECOVERED")
            self.assertEqual([event.event_type for event in events], ["DOWN", "RECOVERED"])

    def test_edited_monitor_discards_in_flight_result(self):
        now = datetime.now(timezone.utc) + timedelta(seconds=1)
        with self.factory() as db:
            job = claim_due(db, set(), 1, now)[0]
        with self.factory() as db:
            monitor = db.get(Monitor, self.monitor_id)
            monitor.url = "https://example.org/health"
            db.commit()
        with self.factory() as db:
            self.assertFalse(record_result(db, job, ProbeResult(now, True, 10, 200)))
            self.assertEqual(len(db.scalars(select(Check)).all()), 0)


class HistoryApiTests(unittest.TestCase):
    def setUp(self):
        self.engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
        Base.metadata.create_all(self.engine)
        self.factory = sessionmaker(self.engine, expire_on_commit=False)

        def override_db():
            with self.factory() as db:
                yield db

        app.dependency_overrides[get_db] = override_db
        with self.factory() as db:
            user = User(email="admin@example.com", password_hash=hash_password("correct horse battery staple"))
            db.add(user)
            db.flush()
            monitor = Monitor(owner_id=user.id, name="Demo", url="http://demo-target:8080/health", expected_status=200,
                              interval_seconds=60, timeout_seconds=5, enabled=True, current_state="UP")
            db.add(monitor)
            db.flush()
            self.monitor_id = monitor.id
            now = datetime.now(timezone.utc)
            for i, duration in enumerate((100, 200, 300)):
                db.add(Check(monitor_id=monitor.id, checked_at=now - timedelta(minutes=i), success=True, duration_ms=duration, http_status=200))
            db.add(Check(monitor_id=monitor.id, checked_at=now - timedelta(minutes=3), success=False, duration_ms=500, http_status=500))
            db.add(Check(monitor_id=monitor.id, checked_at=now - timedelta(days=31), success=False, duration_ms=500, http_status=500))
            db.commit()
        self.client = TestClient(app)
        self.client.post("/api/auth/login", json={"email": "admin@example.com", "password": "correct horse battery staple"},
                         headers={"Origin": "http://localhost:5173"})

    def tearDown(self):
        self.client.close()
        app.dependency_overrides.clear()
        self.engine.dispose()

    def test_paginated_history_and_metrics(self):
        path = f"/api/monitors/{self.monitor_id}"
        page = self.client.get(path + "/checks", params={"page_size": 2}).json()
        self.assertEqual((page["total"], len(page["items"])), (4, 2))
        self.assertEqual(self.client.get(path + "/checks", params={"page": 2, "page_size": 2}).json()["total"], 4)
        metrics = self.client.get(path + "/metrics").json()
        self.assertEqual(metrics["uptime_percent"], 75.0)
        self.assertEqual(metrics["latency_p50_ms"], 200)
        self.assertEqual(metrics["latency_p95_ms"], 290)
        self.assertEqual(metrics["failure_count"], 1)
        self.assertTrue(metrics["checker_stale"])
        self.assertEqual(self.client.get(path + "/checks", params={"window": "invalid"}).status_code, 422)


if __name__ == "__main__":
    unittest.main()
