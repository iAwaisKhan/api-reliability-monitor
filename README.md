# API Reliability Monitor

[![Verify](https://github.com/iAwaisKhan/api-reliability-monitor/actions/workflows/ci.yml/badge.svg)](https://github.com/iAwaisKhan/api-reliability-monitor/actions/workflows/ci.yml)

API Reliability Monitor is a local monitoring application built with a React/Vite dashboard, FastAPI API, PostgreSQL, a scheduled checker, a separate email dispatcher, a controllable demo endpoint, and Mailpit. Checks, incident transitions, metrics, and notification delivery state are persisted.

![Monitor details from a local outage and recovery demo](docs/screenshots/monitor-details.png)

The screenshot shows a controlled incident: three failed checks, one closed incident, and sent DOWN and RECOVERED alerts. It is local demo evidence, not a public uptime claim.


## Local setup

Prerequisites: Docker Desktop with its Linux engine running and Docker Compose. Copy `.env.example` to `.env`, then replace `SESSION_SECRET` and the local database password in both `POSTGRES_PASSWORD` and `DATABASE_URL`. Keep `.env` out of Git.

```powershell
Copy-Item .env.example .env
docker compose up --build -d
docker compose exec api python -m app.cli create-admin --email you@example.com
```

Open the dashboard at http://localhost:5174. The API liveness endpoint is http://localhost:8001/healthz and its OpenAPI UI is http://localhost:8001/docs. The local demo target control page is http://localhost:8081. Captured alert emails appear in Mailpit at http://localhost:8025. The API container runs `alembic upgrade head` before serving requests. For a manual migration run, use `docker compose exec api alembic upgrade head`.

The local demo monitor URL is `http://demo-target:8080/health`. It is accepted only when `ALLOW_LOCAL_DEMO_TARGET=true`; production must set this false. Regular targets must be public HTTPS URLs. The checker resolves the hostname again before each request with a bounded DNS lifetime, rejects any non-public DNS answer, connects to a selected validated IP, verifies TLS against the original hostname, and does not follow redirects. DNS, connection, and response work share the configured check timeout budget.

## Check and incident behavior

The separate checker polls every five seconds. It claims due enabled monitors and advances `next_run_at` in a short database transaction before network I/O. Up to eight checks can be in flight. Each completed GET stores timestamp, HTTP status or sanitized error, success, and measured duration. Success requires an exact match with the configured HTTP status. Missed runs are not fabricated as results.

An UNKNOWN monitor becomes UP after its first success. Three consecutive failures mark it DOWN and open one incident; the first failure is `started_at` and the third is `detected_at`. Two consecutive successes while DOWN close that incident; the first recovery success is `recovered_at` and the second is `recovery_confirmed_at`. Pausing does not imply recovery. DOWN and RECOVERED events are inserted once into the notification outbox.

The dispatcher claims pending or failed events, sends one plain-text email to the administrator, and marks each event `SENT` or schedules a retry. A RECOVERED alert waits for its incident's DOWN alert to be sent. Retries use exponential backoff from 30 seconds to one hour. An expired `SENDING` lease is reclaimed after a worker crash. The email contains monitor name, incident ID, relevant timestamps, and a dashboard link; it omits the target URL query string and credentials. A crash after SMTP accepts a message but before `SENT` is committed can cause a duplicate physical email; the incident and logical outbox event remain unique.

Local SMTP defaults to `mailpit:1025`. For a real SMTP server, set `SMTP_HOST`, `SMTP_PORT`, `SMTP_FROM`, and `SMTP_STARTTLS=true` in `.env`; set `SMTP_USERNAME` and `SMTP_PASSWORD` if authentication is required. The application rejects SMTP credentials when STARTTLS is disabled. Mailpit stores mail in its container; this development setup does not persist its inbox across a container restart.

The dashboard refreshes monitor status every 15 seconds and open details every 30 seconds, shows UP/DOWN/UNKNOWN/PAUSED counts, and warns when a worker heartbeat is stale or a scheduled check is overdue. If a refresh fails, it marks the visible data as last known. Changing the 24h/7d/30d window clears old detail data until the new window loads. The detail view offers recent checks, incidents, alert delivery states, and metrics, and plots the latest 100 successful latency samples in the selected window. Uptime is successful completed checks divided by all completed checks in the window. p50/p95 latency uses successful checks only. No samples are shown as N/A. PostgreSQL computes counts and latency percentiles in the database.

## Current API

- `GET /healthz`: public liveness only.
- `POST /api/auth/login`, `POST /api/auth/logout`, `GET /api/me`: one bootstrap admin with signed, expiring session cookie. Failed login attempts are limited to five per IP and email pair and twenty per IP in a fifteen-minute window; excess attempts return `429` with `Retry-After`.
- `GET/POST /api/monitors`, `GET/PATCH/DELETE /api/monitors/{id}`: authenticated monitor CRUD.
- `GET /api/monitors/{id}/checks?window=24h&page=1&page_size=25`: paginated completed checks (`items`, `page`, `page_size`, `total`). Windows are `24h`, `7d`, or `30d`; maximum page size is 100.
- `GET /api/monitors/{id}/metrics?window=24h`: uptime, failure count, p50/p95 latency, latest state, and checker freshness.
- `GET /api/monitors/{id}/incidents?page=1&page_size=25`: paginated incident history with DOWN/RECOVERED delivery states and attempts.
- `POST /api/monitors/{id}/check-now`: queue one enabled monitor for an immediate check (`202`). Returns `409` when paused, already queued, or in flight, and `429` during the 10-second cooldown.
- `GET /api/system/health`: protected database, checker, and dispatcher heartbeat view, including an `overdue_checks` count. Stale heartbeats and overdue scheduled checks warn about outdated states or delayed alerts.

Write requests require an `Origin` header matching `APP_ORIGIN`. The frontend supplies it through the browser.

## Verification

From `backend/`, install `requirements-dev.txt` and run `python -m unittest discover -s tests -v`. From `frontend/`, run `npm ci` and `npm run build`. With the local stack and Google Chrome running, `npm run test:ui` checks sign-in and the main dashboard controls using the ignored `.local-admin-credentials` file. GitHub Actions runs the backend and build checks on pushes and pull requests. The seven-service Compose stack starts with API and database health checks.

Run the repeatable local acceptance demo after creating an administrator:

```powershell
python scripts/acceptance_demo.py --email you@example.com
```

The script prompts for the password, creates a demo monitor, drives one 200 check, three 500 checks, then two 200 checks with the normal Check now cooldown. It verifies one closed incident, both `SENT` events, and two Mailpit messages. It leaves the monitor for dashboard review and writes IDs to the ignored `artifacts/local-acceptance.json`. For an isolated stack on different ports, set `ACCEPTANCE_API_URL`, `ACCEPTANCE_DEMO_URL`, `ACCEPTANCE_MAILPIT_URL`, and `ACCEPTANCE_ORIGIN` before running it.

Latest local checks: 28 backend tests, the frontend production build, and the Chrome dashboard smoke test passed. The login-bucket cleanup preview ran against local PostgreSQL without deleting data.

Release verification on 2026-12-07 passed 23 backend tests, the frontend production build, Compose configuration validation, and the acceptance sequence against a fresh checkout and separate database. A backup was restored into a separate database; the source and restored counts matched for monitors, checks, incidents, and notifications. The retention command's preview ran against the local PostgreSQL database without deleting data.

A live PostgreSQL/demo run verified a scheduled 200 check, three consecutive 500 checks opening one incident, two 200 checks recovering the same incident, a real timeout stored as `TIMEOUT`, and a healthy check clearing the streak. Stopping the checker made `/api/system/health` report a stale heartbeat; restarting it restored freshness. A later local run verified a queued Check now request, SMTP failure while Mailpit was stopped, the DOWN event sent on retry, the RECOVERED event sent after recovery, and two captured Mailpit messages. Both worker heartbeats were fresh afterward. On 2026-12-16, the signed-in dashboard was inspected in headless Chrome at 1440, 390, and 320 pixel widths. The chart and history rendered, the page had no horizontal overflow or browser errors, and the scrollable history accepted keyboard focus.

For a fresh setup, run `create-admin` and choose a new password. Never commit credentials. Local operators can preview and apply explicit check and login bucket cleanup with `python -m app.maintenance cleanup-checks` and `python -m app.maintenance cleanup-login-attempts`; see [OPERATIONS.md](OPERATIONS.md) for commands, backup rehearsal, and fault response.

This is a verified local project. Public hosting, continuous uptime, real SMTP delivery, and cross-site cookies have not been verified. A Vercel frontend alone would not run the continuous checker, dispatcher, and PostgreSQL database.

## Project documents

The separate BRD, SRS, FRD, NFR, HLD, LLD, SDS, DRS, database, API, RTM, test, deployment, and maintenance documents are in `documents/`. Those are specifications; the verified implementation status is recorded here.
