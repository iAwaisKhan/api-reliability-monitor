# Local operations runbook

This project is verified as a local Docker Compose application. It does not provide continuous monitoring while Docker Desktop or the developer laptop is off. Public deployment requires an always-on checker and dispatcher, persistent PostgreSQL with backups, HTTPS, and a tested cookie/origin setup.

## Daily checks

1. Run `docker compose ps` and check that `db` and `api` are healthy and `checker` and `dispatcher` are running.
2. Sign in at http://localhost:5174 and confirm that the worker warnings are absent.
3. Review any `FAILED` notification rows, `DOWN` monitors, and overdue checks in the dashboard. The protected `/api/system/health` endpoint reports heartbeat timestamps and the `overdue_checks` count. An overdue count above zero can indicate a stuck checker even when its heartbeat is fresh.
4. Review `docker compose logs --tail 100 checker dispatcher api` for sanitized errors. Never paste `.env`, cookies, or database dumps into an issue.

## Data retention

Raw check samples are retained for 30 days by an explicit operator command. Nothing runs cleanup automatically. Preview first:

```powershell
docker compose exec -T api python -m app.maintenance cleanup-checks
```

Then apply when the count and cutoff are correct:

```powershell
docker compose exec -T api python -m app.maintenance cleanup-checks --apply
```

`--days` changes the cutoff; the default is 30. The command deletes only checks older than the cutoff. Incident timestamps and notification records remain. Foreign keys from incidents to deleted checks become null. Explicit monitor deletion is a separate operation that removes that monitor's history.

Login throttle buckets can be previewed and removed separately. The default cutoff is 24 hours, beyond the 15-minute throttle window:

```powershell
docker compose exec -T api python -m app.maintenance cleanup-login-attempts
docker compose exec -T api python -m app.maintenance cleanup-login-attempts --apply
```

`--hours` changes the cutoff. Preview before applying; neither command touches users or sessions.

## Backup and restore rehearsal

Run a backup before schema changes or cleanup. The following commands keep the dump in the ignored `artifacts/` directory and restore it into a separate local database. Replace the timestamped name as needed. Treat dumps as sensitive.

```powershell
New-Item -ItemType Directory -Force artifacts | Out-Null
docker compose exec -T db pg_dump -U api_monitor -d api_monitor --format=custom --file=/tmp/api_monitor.dump
docker compose cp db:/tmp/api_monitor.dump artifacts/api_monitor.dump
docker compose exec -T db createdb -U api_monitor api_monitor_restore_test
docker compose cp artifacts/api_monitor.dump db:/tmp/api_monitor_restore.dump
docker compose exec -T db pg_restore -U api_monitor -d api_monitor_restore_test /tmp/api_monitor_restore.dump
docker compose exec -T db psql -U api_monitor -d api_monitor_restore_test -c "SELECT COUNT(*) FROM monitors;"
```

Compare monitor, check, incident, and notification counts with the source database before calling the backup verified. The restore database is intentionally separate from the live app. Remove it only after the rehearsal is recorded and no longer needed.

A local restore rehearsal on 2026-12-07 matched source and restored counts: 3 monitors, 176 checks, 3 incidents, and 6 notifications. The isolated restore database was then removed. This confirms the local dump and restore path; repeat it for any hosted database before relying on those backups.

## Fault response

| Symptom | Check | Recovery |
| --- | --- | --- |
| API unavailable | `docker compose logs --tail 100 api db` | Start Docker Desktop, then `docker compose up -d`; verify `/healthz` and login. |
| Stale checker | `docker compose ps checker` and checker logs | `docker compose restart checker`; verify a new heartbeat and completed check. |
| Overdue checks with a fresh heartbeat | `/api/system/health`, checker logs, and target DNS latency | Inspect slow or blocked checks; verify `overdue_checks` returns to zero after the checker recovers. |
| Stale dispatcher or failed alerts | Dispatcher logs, SMTP settings, Mailpit | Restore SMTP service and wait for retry; verify event becomes `SENT`. |
| Target stays DOWN | Latest check error type and demo target mode | Restore target, request checks, and confirm two successive successes. |
| Database outage | DB health, storage, and logs | Restore DB service or a verified backup into a new database; check migrations before reconnecting the app. |

An SMTP server can accept mail just before the dispatcher crashes. If the database has not recorded `SENT`, the retry can deliver a duplicate physical email. The outbox still has one logical event per incident transition.

## Release checks

Run backend tests, the frontend build, `docker compose config --quiet`, and `scripts/acceptance_demo.py`. GitHub Actions checks the backend and frontend on every push and pull request; the Compose acceptance demo remains a local release check. Keep `ALLOW_LOCAL_DEMO_TARGET=false` outside development. Verify a real deployment's HTTPS, cookie attributes, CORS, SMTP, backups, and worker uptime before describing it as continuously hosted.

The Compose API enables Uvicorn reload for local development. A deployment using `backend/start.sh` defaults to a normal server process; set `UVICORN_RELOAD=true` only for development. Login throttling uses the request IP reported to FastAPI. Behind a reverse proxy, configure trusted proxy forwarding at the deployment edge and test that distinct clients are counted separately. The `login_attempts` table stores keyed hashes of IP and email buckets; review and prune old rows as part of database maintenance.
