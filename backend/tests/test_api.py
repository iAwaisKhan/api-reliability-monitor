import os
import unittest
from datetime import datetime, timedelta, timezone

os.environ.setdefault("SESSION_SECRET", "test-only-secret-with-more-than-thirty-two-characters")
os.environ.setdefault("APP_ORIGIN", "http://localhost:5173")
os.environ.setdefault("COOKIE_SECURE", "false")
os.environ.setdefault("ALLOW_LOCAL_DEMO_TARGET", "true")

from fastapi.testclient import TestClient
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.auth import hash_password
from app.db import Base, get_db
from app.main import app
from app.models import LoginAttempt, User


class ApiTests(unittest.TestCase):
    def setUp(self):
        self.engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
        Base.metadata.create_all(self.engine)
        self.factory = sessionmaker(self.engine, expire_on_commit=False)

        def override_db():
            with self.factory() as db:
                yield db

        app.dependency_overrides[get_db] = override_db
        with self.factory() as db:
            db.add(User(email="admin@example.com", password_hash=hash_password("correct horse battery staple")))
            db.commit()
        self.client = TestClient(app)
        self.origin = {"Origin": "http://localhost:5173"}

    def tearDown(self):
        self.client.close()
        app.dependency_overrides.clear()
        self.engine.dispose()

    def login(self):
        response = self.client.post("/api/auth/login", json={"email": "admin@example.com", "password": "correct horse battery staple"}, headers=self.origin)
        self.assertEqual(response.status_code, 204)

    def test_health_and_authentication(self):
        self.assertEqual(self.client.get("/healthz").json(), {"status": "ok"})
        self.assertEqual(self.client.get("/api/monitors").status_code, 401)
        self.assertEqual(self.client.post("/api/auth/login", json={"email": "admin@example.com", "password": "wrong"}, headers=self.origin).status_code, 401)
        self.assertEqual(self.client.post("/api/auth/login", json={"email": "admin@example.com", "password": "correct horse battery staple"}).status_code, 403)
        self.login()
        self.assertEqual(self.client.get("/api/me").json()["email"], "admin@example.com")
        self.assertTrue(self.client.get("/api/system/health").json()["checker_stale"])
        self.assertEqual(self.client.post("/api/auth/logout", headers=self.origin).status_code, 204)
        self.assertEqual(self.client.get("/api/me").status_code, 401)

    def test_failed_login_is_limited_and_recovers_after_window(self):
        credentials = {"email": "admin@example.com", "password": "wrong"}
        for _ in range(5):
            self.assertEqual(self.client.post("/api/auth/login", json=credentials, headers=self.origin).status_code, 401)
        blocked = self.client.post("/api/auth/login", json={**credentials, "password": "correct horse battery staple"}, headers=self.origin)
        self.assertEqual(blocked.status_code, 429)
        self.assertGreater(int(blocked.headers["Retry-After"]), 0)
        with self.factory() as db:
            for row in db.scalars(select(LoginAttempt)):
                row.window_started_at = datetime.now(timezone.utc) - timedelta(minutes=16)
            db.commit()
        self.login()
        with self.factory() as db:
            self.assertEqual(db.scalars(select(LoginAttempt)).all(), [])

    def test_failed_logins_across_emails_share_ip_limit(self):
        for index in range(20):
            response = self.client.post("/api/auth/login", json={"email": f"other{index}@example.com", "password": "wrong"}, headers=self.origin)
            self.assertEqual(response.status_code, 401)
        blocked = self.client.post("/api/auth/login", json={"email": "admin@example.com", "password": "correct horse battery staple"}, headers=self.origin)
        self.assertEqual(blocked.status_code, 429)

    def test_create_edit_pause_resume_delete(self):
        self.login()
        payload = {"name": " Demo API ", "url": "http://demo-target:8080/health", "expected_status": 200, "interval_seconds": 60, "timeout_seconds": 5}
        response = self.client.post("/api/monitors", json=payload, headers=self.origin)
        self.assertEqual(response.status_code, 201, response.text)
        monitor = response.json()
        self.assertEqual(monitor["name"], "Demo API")
        self.assertEqual(monitor["current_state"], "UNKNOWN")
        monitor_id = monitor["id"]
        self.assertEqual(len(self.client.get("/api/monitors").json()), 1)
        self.assertEqual(self.client.patch(f"/api/monitors/{monitor_id}", json={"enabled": False}, headers=self.origin).json()["enabled"], False)
        self.assertEqual(self.client.patch(f"/api/monitors/{monitor_id}", json={"enabled": True}, headers=self.origin).json()["enabled"], True)
        self.assertEqual(self.client.patch(f"/api/monitors/{monitor_id}", json={"name": "Demo renamed"}, headers=self.origin).json()["name"], "Demo renamed")
        self.assertEqual(self.client.delete(f"/api/monitors/{monitor_id}", headers=self.origin).status_code, 204)
        self.assertEqual(self.client.get(f"/api/monitors/{monitor_id}").status_code, 404)

    def test_validation_and_origin(self):
        self.login()
        base = {"name": "Unsafe", "url": "http://127.0.0.1:8080/health", "expected_status": 200, "interval_seconds": 60, "timeout_seconds": 5}
        self.assertEqual(self.client.post("/api/monitors", json=base, headers=self.origin).status_code, 422)
        self.assertEqual(self.client.post("/api/monitors", json={**base, "url": "https://127.0.0.1/health"}, headers=self.origin).status_code, 422)
        self.assertEqual(self.client.post("/api/monitors", json={**base, "url": "http://demo-target:8080/health", "interval_seconds": 1}, headers=self.origin).status_code, 422)
        self.assertEqual(self.client.post("/api/monitors", json={**base, "url": "http://demo-target:8080/health", "expected_status": 302}, headers=self.origin).status_code, 422)
        self.assertEqual(self.client.post("/api/monitors", json={**base, "url": "http://demo-target:8080/health"}).status_code, 403)


if __name__ == "__main__":
    unittest.main()
