# API Reliability Monitor

Current implementation of a solo placement project. The local stack has a React/Vite dashboard, FastAPI API, PostgreSQL, a separate scheduled checker, a controllable demo endpoint, and Mailpit. Checks, incident transitions, metrics, and a notification outbox are persisted. SMTP delivery and its retry worker are the next milestone; `PENDING` outbox rows do not mean email was sent.

## Local setup

Prerequisites: Docker Desktop with its Linux engine running and Docker Compose. Copy `.env.example` to `.env`, then replace `SESSION_SECRET` and the local database password in both `POSTGRES_PASSWORD` and `DATABASE_URL`. Keep `.env` out of Git.

```powershell
Copy-Item .env.example .env
docker compose up --build -d
docker compose exec api python -m app.cli create-admin --email you@example.com
```

Open the dashboard at http://localhost:5174. The API liveness endpoint is http://localhost:8001/healthz and its OpenAPI UI is http://localhost:8001/docs. The local demo target control page is http://localhost:8081. Mailpit is at http://localhost:8025 for the upcoming email work. The API container runs `alembic upgrade head` before serving requests. For a manual migration run, use `docker compose exec api alembic upgrade head`.

The local demo monitor URL is `http://demo-target:8080/health`. It is accepted only when `ALLOW_LOCAL_DEMO_TARGET=true`; production must set this false. Regular targets must be public HTTPS URLs. The checker resolves the hostname again before each request, rejects any non-public DNS answer, connects to a selected validated IP, verifies TLS against the original hostname, and does not follow redirects.

## Check and incident behavior

The separate checker polls every five seconds. It claims due enabled monitors and advances `next_run_at` in a short database transaction before network I/O. Up to eight checks can be in flight. Each completed GET stores timestamp, HTTP status or sanitized error, success, and measured duration. Success requires an exact match with the configured HTTP status. Missed runs are not fabricated as results.

An UNKNOWN monitor becomes UP after its first success. Three consecutive failures mark it DOWN and open one incident; the first failure is `started_at` and the third is `detected_at`. Two consecutive successes while DOWN close that incident; the first recovery success is `recovered_at` and the second is `recovery_confirmed_at`. Pausing does not imply recovery. DOWN and RECOVERED events are inserted once into the notification outbox but remain pending until the email dispatcher is implemented.

The dashboard refreshes every 15 seconds, shows UP/DOWN/UNKNOWN/PAUSED counts and a stale-checker warning, and offers recent checks and 24h/7d/30d metrics per monitor. Uptime is successful completed checks divided by all completed checks in the window. p50/p95 latency uses successful checks only. No samples are shown as N/A.

## Current API

- `GET /healthz`: public liveness only.
- `POST /api/auth/login`, `POST /api/auth/logout`, `GET /api/me`: one bootstrap admin with signed, expiring session cookie.
- `GET/POST /api/monitors`, `GET/PATCH/DELETE /api/monitors/{id}`: authenticated monitor CRUD.
- `GET /api/monitors/{id}/checks?window=24h&page=1&page_size=25`: paginated completed checks (`items`, `page`, `page_size`, `total`). Windows are `24h`, `7d`, or `30d`; maximum page size is 100.
- `GET /api/monitors/{id}/metrics?window=24h`: uptime, failure count, p50/p95 latency, latest state, and checker freshness.
- `GET /api/system/health`: protected database and checker heartbeat view. A stale heartbeat warns that monitor states may be out of date.

Write requests require an `Origin` header matching `APP_ORIGIN`. The frontend supplies it through the browser.

## Verification

From `backend/`, run `python -m unittest discover -s tests -v` after installing backend dependencies. From `frontend/`, run `npm ci` and `npm run build`. On this machine, all 11 backend tests and the frontend production build passed. The six-service Compose stack started, with API and database healthy.

A live PostgreSQL/demo run verified a scheduled 200 check, three consecutive 500 checks opening one incident, two 200 checks recovering the same incident, a real timeout stored as `TIMEOUT`, and a healthy check clearing the streak. Metrics and the two pending outbox events matched the stored results. Stopping the checker made `/api/system/health` report a stale heartbeat; restarting it restored freshness. The sign-in page was visually checked; the signed-in dashboard has not yet been visually inspected.

The local administrator for this workspace has its email and password in the ignored `.local-admin-credentials` file. For a fresh setup, run `create-admin` and choose a new password. Do not commit the credentials file.

## Project documents

The separate BRD, SRS, FRD, NFR, HLD, LLD, SDS, DRS, database, API, RTM, test, deployment, and maintenance documents are in `documents/`. Those are specifications; the verified implementation status is recorded here.
