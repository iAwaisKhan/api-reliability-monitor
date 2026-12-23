# API Reliability Monitor

[![Verify](https://github.com/iAwaisKhan/api-reliability-monitor/actions/workflows/ci.yml/badge.svg)](https://github.com/iAwaisKhan/api-reliability-monitor/actions/workflows/ci.yml)

A local API monitoring application that schedules HTTP checks, tracks incidents, measures latency and uptime, and sends email alerts on outage and recovery. Built with React, FastAPI, PostgreSQL, and Docker Compose.

## Screenshots

<img src="docs/screenshots/dashboard-public-apis.png" alt="Dashboard monitoring GitHub API, HTTPBingo API, and a local alert demo" width="900">

*Dashboard with public HTTPS test endpoints and a local demo target.*

<img src="docs/screenshots/monitor-metrics.png" alt="Monitor details showing uptime, latency percentiles, chart, and recent checks" width="900">

*Monitor details from a local test run. Values are snapshots, not live service guarantees.*

## Features

- Scheduled checks with configurable interval, timeout, and expected HTTP status.
- Incident detection after three failures; recovery after two successful checks.
- Dashboard with status, check history, incidents, uptime, and p50/p95 latency.
- Email alerts through a separate dispatcher with retries and delivery state.
- URL validation, bounded DNS resolution, signed sessions, and login throttling.

## Run locally

Requires Docker Desktop and Docker Compose. Copy `.env.example` to `.env`, then set `SESSION_SECRET` and use the same database password in `POSTGRES_PASSWORD` and `DATABASE_URL`.

```powershell
Copy-Item .env.example .env
docker compose up --build -d
docker compose exec api python -m app.cli create-admin --email you@example.com
```

Open the [dashboard](http://localhost:5174). The [API documentation](http://localhost:8001/docs), [demo target](http://localhost:8081), and [Mailpit inbox](http://localhost:8025) are also available locally. Regular monitor targets must be public HTTPS URLs; `http://demo-target:8080/health` is accepted only when `ALLOW_LOCAL_DEMO_TARGET=true` for local development.

## Verify

```powershell
cd backend
python -m pip install -r requirements-dev.txt
python -m unittest discover -s tests -v

cd ../frontend
npm ci
npm run build
```

With the local stack running and Google Chrome installed, run `npm run test:ui` from `frontend/`. Provide `E2E_EMAIL` and `E2E_PASSWORD`, or use an ignored `.local-admin-credentials` file with the email and password on separate lines. The repeatable outage and recovery test is `python scripts/acceptance_demo.py --email you@example.com` from the project root.

For maintenance, backups, and fault response, see [OPERATIONS.md](OPERATIONS.md). Detailed project specifications are in [documents/](documents/).

**Scope:** The stack has been verified locally. It is not presented as a continuously hosted monitoring service.
