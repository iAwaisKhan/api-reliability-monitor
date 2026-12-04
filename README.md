# API Reliability Monitor

Foundation for a solo placement project. The local stack has a React/Vite dashboard, FastAPI admin and monitor configuration API, PostgreSQL schema, and controllable demo endpoint. Scheduled checks, incident transitions, metrics, and email delivery are later milestones.

## Local setup

Prerequisites: Docker Desktop with its Linux engine running and Docker Compose. Copy `.env.example` to `.env`, then replace `SESSION_SECRET` and the local database password. Keep `.env` out of Git.

```powershell
Copy-Item .env.example .env
docker compose up --build -d
docker compose exec api python -m app.cli create-admin --email you@example.com
```

Open the dashboard at http://localhost:5174. The API liveness endpoint is http://localhost:8001/healthz. The demo target control page is http://localhost:8081. Mailpit is at http://localhost:8025 for later email work. The API container runs `alembic upgrade head` before serving requests.

The development demo monitor URL is `http://demo-target:8080/health`. It is accepted only when `ALLOW_LOCAL_DEMO_TARGET=true`. Regular targets must be public HTTPS URLs.

## Current API

- `GET /healthz`: public liveness only.
- `POST /api/auth/login`, `POST /api/auth/logout`, `GET /api/me`: bootstrap admin with signed, expiring session cookie.
- `GET/POST /api/monitors`, `GET/PATCH/DELETE /api/monitors/{id}`: authenticated monitor CRUD.
- `GET /api/system/health`: protected database and future checker heartbeat view.

Write requests require an `Origin` header matching `APP_ORIGIN`. API schemas are at http://localhost:8001/docs.

## Verification

From `backend/`, run `python -m unittest discover -s tests -v`. From `frontend/`, run `npm ci` and `npm run build`. API authentication and monitor CRUD were verified against PostgreSQL, along with the frontend build and sign-in page.

## Project documents

The separate BRD, SRS, FRD, NFR, HLD, LLD, SDS, DRS, database, API, RTM, test, deployment, and maintenance documents are in `documents/`.
