# Infra Drift Monitor

Desired-vs-observed configuration drift detection for infrastructure
resources. You declare what a resource *should* look like; collectors
report what it *actually* looks like; the service diffs the two at path
level and manages the lifecycle of each drifting path
(`open → acknowledged → auto-resolved`).

Built with FastAPI, SQLAlchemy 2.0 and Alembic. SQLite for local dev,
PostgreSQL in CI (and via docker-compose).

## Why this exists

Manual console changes ("just open the security group for a minute") are
how environments quietly stop matching their IaC. Terraform plans catch
drift only when someone runs them. This service is the always-on
counterpart: any collector that can POST JSON (AWS Config, a cron job
calling `describe-*`, an agent) feeds observed snapshots, and drift
becomes a tracked, acknowledgeable event instead of a surprise.

## Concepts

- **Resource** — name + environment (unique together), kind, owner,
  `desired_config` (arbitrary JSON object), plus two path-pattern lists:
  - `ignore_paths`: volatile paths that never count as drift
    (fnmatch patterns over dotted paths, e.g. `tags.last_seen`, `meta.*`);
  - `critical_paths`: paths whose drift is `critical` severity
    (e.g. `network.*`). Everything else is `warning` for
    changed/removed and `info` for added.
- **Snapshot** — one observed config from a collector. Ingestion is
  idempotent on `(resource, source, external_id)`: a retry with the same
  payload returns the original snapshot with `replayed: true`; reusing
  the id with a *different* payload is a 409, because that means the
  collector's ids are not trustworthy.
- **Drift event** — one per drifting path. Repeated snapshots update
  `last_seen_at` instead of duplicating events; acknowledgement survives
  while the drift persists; when a snapshot (or a desired-config update)
  shows the path back in sync, the event auto-resolves. If the path
  drifts again later, a new event opens, so history is preserved.

Diff rules (pure module, `app/diff.py`): dicts recurse with dotted paths;
lists and scalars compare as a whole (list order matters — ignore the
path if it shouldn't); an added/removed subtree is a single event at its
root; `1` vs `"1"` is a change.

## API

| Method | Path | Notes |
|---|---|---|
| GET | `/health` | |
| POST | `/resources` | 409 on duplicate name+environment |
| GET | `/resources?environment=&kind=&has_open_drift=` | |
| GET | `/resources/{id}` | includes `open_drift_count` |
| PATCH | `/resources/{id}` | optimistic locking via `expected_version`; re-evaluates the latest snapshot immediately |
| POST | `/resources/{id}/snapshots` | idempotent ingest; returns snapshot + active drifts |
| GET | `/resources/{id}/snapshots?limit=` | newest first |
| GET | `/drift-events?status=&severity=&resource_id=` | |
| POST | `/drift-events/{id}/acknowledge` | 409 if already resolved |
| GET | `/stats/summary?stale_after_hours=24` | totals, active drift by severity, resources with no recent snapshot |

Write endpoints require `X-API-Key` when `ADMIN_API_KEY` is set; unset
means open writes (local dev only). Reads are always open.

Example:

```bash
curl -X POST localhost:8000/resources -H 'Content-Type: application/json' -d '{
  "name": "api-server", "kind": "ec2_instance", "environment": "prod",
  "desired_config": {"network": {"public_ip": false}},
  "critical_paths": ["network.*"]
}'

curl -X POST localhost:8000/resources/1/snapshots -H 'Content-Type: application/json' -d '{
  "source": "aws-config-collector", "external_id": "snap-1",
  "observed_config": {"network": {"public_ip": true}},
  "observed_at": "2026-12-14T12:00:00Z"
}'
# -> status "drift", one critical event at network.public_ip
```

## Running

```bash
python -m venv .venv && source .venv/bin/activate
pip install -r requirements-dev.txt
alembic upgrade head
python -m scripts.seed        # one resource + one critical drift event
uvicorn app.main:app --reload
```

Or with PostgreSQL:

```bash
docker compose up --build     # API on :8009, Postgres on :5439
```

## Tests

```bash
pytest -q                     # 35 passed, 1 skipped (PostgreSQL)
ruff check .
```

The PostgreSQL integration test runs when `TEST_DATABASE_URL` is set;
CI sets it, and also runs the Alembic migration up/down/up against
PostgreSQL 16 before the suite.

Coverage focus: the diff engine (nesting, subtrees, ignore/critical
patterns, type changes), ingestion idempotency and conflict, the full
drift lifecycle (open → acknowledged → resolved → re-drift opens a new
event), desired-config updates re-evaluating the latest snapshot,
optimistic locking, stale-resource stats, and API-key enforcement.

## Limitations (honest ones)

- No collector is included: this is the receiving/tracking side. Feeding
  it from AWS Config or `describe-*` calls is the caller's job.
- Lists compare as a whole; there is no per-element matching (e.g. by a
  `name` key) for lists of objects.
- Acknowledgement is a single actor string, not an identity system;
  write auth is one shared API key, not per-user auth.
- Snapshot history is kept forever; a retention/archival job would be
  needed before running this for years.
- Drift is evaluated on ingest and on desired-config change only — there
  is no scheduler polling cloud APIs.
