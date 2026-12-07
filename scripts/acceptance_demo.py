"""Run the local 200 -> three 500s -> two 200s incident demo.

Uses only Python's standard library. Requires the local Compose stack and a
bootstrap administrator. The created monitor is kept for dashboard review.
"""

import argparse
import getpass
import http.cookiejar
import json
import os
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

API = os.environ.get("ACCEPTANCE_API_URL", "http://localhost:8001")
DEMO = os.environ.get("ACCEPTANCE_DEMO_URL", "http://localhost:8081")
MAILPIT = os.environ.get("ACCEPTANCE_MAILPIT_URL", "http://localhost:8025")
ORIGIN = os.environ.get("ACCEPTANCE_ORIGIN", "http://localhost:5174")


class Client:
    def __init__(self):
        self.opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar()))

    def request(self, method, path, payload=None):
        body = None if payload is None else json.dumps(payload).encode()
        headers = {"Origin": ORIGIN}
        if body is not None:
            headers["Content-Type"] = "application/json"
        request = urllib.request.Request(API + path, body, headers=headers, method=method)
        try:
            with self.opener.open(request, timeout=12) as response:
                data = response.read()
                return response.status, json.loads(data) if data else None
        except urllib.error.HTTPError as exc:
            data = exc.read()
            return exc.code, json.loads(data) if data else None


def set_demo_mode(mode):
    data = urllib.parse.urlencode({"mode": mode}).encode()
    request = urllib.request.Request(DEMO + "/mode", data=data, method="POST")
    with urllib.request.urlopen(request, timeout=12) as response:
        assert response.status == 200  # urllib follows the demo's 303 redirect.


def mailpit_messages():
    with urllib.request.urlopen(MAILPIT + "/api/v1/messages", timeout=12) as response:
        return json.load(response)["messages"]


def wait_until(label, read, predicate, seconds=40):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        value = read()
        if predicate(value):
            return value
        time.sleep(1)
    raise RuntimeError(f"Timed out waiting for {label}")


def queue_check(client, monitor_id):
    end = time.monotonic() + 30
    while time.monotonic() < end:
        status, body = client.request("POST", f"/api/monitors/{monitor_id}/check-now")
        if status == 202:
            return
        if status not in (409, 429):
            raise RuntimeError(f"Check now failed: {status} {body}")
        time.sleep(1)
    raise RuntimeError("Check now was not accepted within 30 seconds")


def main():
    parser = argparse.ArgumentParser(description="Run the API Reliability Monitor local acceptance demo")
    parser.add_argument("--email", help="Administrator email; prompts for password")
    parser.add_argument("--credentials-file", type=Path, help="Local ignored file with email and password on separate lines")
    parser.add_argument("--output", type=Path, default=Path("artifacts/local-acceptance.json"))
    args = parser.parse_args()
    if args.credentials_file:
        email, password = args.credentials_file.read_text().splitlines()[:2]
    elif args.email:
        email, password = args.email, getpass.getpass("Admin password: ")
    else:
        parser.error("Provide --email or --credentials-file")

    client = Client()
    status, body = client.request("POST", "/api/auth/login", {"email": email, "password": password})
    if status != 204:
        raise RuntimeError(f"Login failed: {status} {body}")
    baseline = {item["ID"] for item in mailpit_messages()}
    set_demo_mode("healthy")
    monitor_id = None
    try:
        status, monitor = client.request("POST", "/api/monitors", {
            "name": "Acceptance Demo", "url": "http://demo-target:8080/health",
            "expected_status": 200, "interval_seconds": 3600, "timeout_seconds": 5,
        })
        if status != 201:
            raise RuntimeError(f"Monitor creation failed: {status} {monitor}")
        monitor_id = monitor["id"]
        checks_path = f"/api/monitors/{monitor_id}/checks?window=24h&page_size=100"
        incidents_path = f"/api/monitors/{monitor_id}/incidents"

        def checks():
            code, body = client.request("GET", checks_path)
            if code != 200:
                raise RuntimeError(f"Check history failed: {code} {body}")
            return body["items"]

        samples = []
        first = wait_until("first successful check", checks, lambda items: len(items) >= 1)[0]
        if not first["success"] or first["http_status"] != 200:
            raise RuntimeError(f"Expected first HTTP 200, got {first}")
        samples.append(first)
        print("Initial check: HTTP 200")

        for mode, expected_status in (("failure", 500),) * 3 + (("healthy", 200),) * 2:
            set_demo_mode(mode)
            queue_check(client, monitor_id)
            items = wait_until("next completed check", checks, lambda rows: len(rows) > len(samples))
            latest = items[0]
            if latest["http_status"] != expected_status or latest["success"] != (expected_status == 200):
                raise RuntimeError(f"Expected HTTP {expected_status}, got {latest}")
            samples.append(latest)
            print(f"Check {len(samples)}: HTTP {expected_status}")

        def incident():
            code, body = client.request("GET", incidents_path)
            if code != 200:
                raise RuntimeError(f"Incident history failed: {code} {body}")
            return body["items"][0] if body["items"] else None

        result = wait_until("closed incident and sent alerts", incident, lambda item: item is not None and
            item["state"] == "CLOSED" and {event["event_type"]: event["delivery_state"] for event in item["notifications"]}
            == {"DOWN": "SENT", "RECOVERED": "SENT"})
        messages = wait_until("two Mailpit messages", mailpit_messages,
            lambda items: len([item for item in items if item["ID"] not in baseline and "Acceptance Demo" in item["Subject"]]) >= 2)
        captured = [item for item in messages if item["ID"] not in baseline and "Acceptance Demo" in item["Subject"]]
        evidence = {
            "completed_at": datetime.now(timezone.utc).isoformat(),
            "monitor_id": monitor_id,
            "check_ids_in_sequence": [sample["id"] for sample in samples],
            "http_statuses_in_sequence": [sample["http_status"] for sample in samples],
            "incident_id": result["id"],
            "incident_state": result["state"],
            "notification_ids": {event["event_type"]: event["id"] for event in result["notifications"]},
            "notification_states": {event["event_type"]: event["delivery_state"] for event in result["notifications"]},
            "mailpit_message_ids": [item["ID"] for item in captured],
        }
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(json.dumps(evidence, indent=2) + "\n", encoding="utf-8")
        print(f"Incident {result['id']} closed; DOWN and RECOVERED emails captured")
        print(f"Evidence saved to {args.output}")
    finally:
        set_demo_mode("healthy")
        if monitor_id:
            print(f"Demo monitor {monitor_id} kept for dashboard review")


if __name__ == "__main__":
    main()
