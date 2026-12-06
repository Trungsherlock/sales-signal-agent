# Sales Signal Agent

A portfolio project that turns product-usage signals into human-reviewed sales
recommendations. **M0, M2, and the M3 data tools are implemented. HubSpot has been
verified live; the M1 Slack callback is implemented, with its live round trip pending.**
M2 adds the six-table PostgreSQL schema, Alembic migrations, and authenticated
event ingestion. Signal evaluation, sales reviews, and LLM processing are planned
in later milestones.
No performance results have been measured.

## Run locally with Docker

Install Docker Desktop with Linux containers and start it. From PowerShell:

```powershell
if (-not (Test-Path .env)) { Copy-Item .env.example .env }
docker compose up --build -d --wait
docker compose ps
Invoke-RestMethod http://localhost:8000/healthz
Invoke-RestMethod http://localhost:8000/readyz
```

Local startup needs no external API keys. The local-only database credentials are configured
in Compose. PostgreSQL is exposed locally on port 55432 to avoid conflicts with
port 5432; containers connect to `db:5432`. `/healthz` reports process liveness; `/readyz` runs `SELECT 1` against
PostgreSQL and returns HTTP 503 when unavailable. API docs: http://localhost:8000/docs.
The one-shot `migrate` service applies `alembic upgrade head` before the API and
worker start. It should show `Exited (0)` in `docker compose ps -a`; that is expected.

```powershell
docker compose logs worker
docker compose down
```

The worker currently checks database connectivity on each polling cycle. It does
not process events or contact external services yet. PostgreSQL data persists in
a named Docker volume when containers are stopped.

## Python development

Install uv; Python 3.12 is selected by `.python-version`.

```powershell
uv sync --locked
docker compose up -d db
uv run alembic upgrade head
uv run uvicorn app.main:app --reload
```

In another terminal, `uv run python -m app.worker --once` checks worker database
connectivity. Run `uv run ruff check .` and `uv run ruff format --check .` for lint
and formatting.

Integration settings may remain blank until M1. Configure comma-separated Slack
reviewer IDs in `SLACK_REVIEWER_IDS`. Secrets belong in the ignored `.env` file.
The product catalog is fictional and contains no pricing.

## M1 integration checks

Follow [the integration setup guide](docs/integration-notes.md) to configure a demo
HubSpot account, Slack app, and HTTPS tunnel. Keep credentials in `.env`.

```powershell
uv sync --locked
uv run python -m scripts.spike_hubspot --list-owners
uv run python -m scripts.spike_hubspot --owner-id YOUR_OWNER_ID
uv run python -m scripts.spike_slack --check
uv run python -m scripts.spike_slack
```

The HubSpot spike creates/reuses fictional records and verifies an associated task
update. The Slack spike posts a button; click it and confirm the modal to exercise
the signed callback. Spike evidence is kept in ignored `.local/` files. These
commands make live API calls; the tests below do not. M1 needs no LLM API credit.

## M2 event ingestion

Set `INGEST_API_KEY` in `.env` to your local ingestion key, then recreate the API
with `docker compose up -d --wait`. Send it in the `X-API-Key` header.

`POST /v1/events` accepts `plan_limit_hit`, `teammate_invited`, `teammate_joined`,
and `feature_used`. The tagged request schema is available in `/docs`. Times must
include a UTC offset; they are normalized to UTC. Additional fields in `properties`
are preserved, including in duplicate comparisons. Unknown top-level fields are
rejected, so clients cannot supply `received_at` or `processed_at`.

| Request | Result |
| --- | --- |
| First valid event | `201`, `status: accepted` |
| Same ID and canonical payload | `200`, `status: duplicate` |
| Same ID with different content | `409`; original row preserved |
| Unknown account or invalid event fields | `422` |
| Missing/wrong/unconfigured API key | `401` |

The request only writes to PostgreSQL. It makes no HubSpot, Slack, or LLM calls.
`occurred_at` is the source event time; `received_at` is assigned by the database.
Duplicates preserve the original receipt time. Equivalent timestamp offsets and
JSON key order are normalized before hashing. Late and future events can be
stored; evaluation-window handling comes in M4.

An account must exist before events are accepted. There is no public
account-creation endpoint; use the M3 seed below.

The migration creates `accounts`, `events`, `signal_runs`, `recommendations`,
`reviews`, and `delivery_jobs`. Assessment, review, generation, and delivery status
are separate fields with database checks. PostgreSQL enforces one awaiting review
per account, one decision per recommendation/draft version, and one job per
recommendation/destination/operation. Tables exist for later milestones; M2 does
not generate recommendations or execute delivery jobs.

For an explicit migration check:

```powershell
uv run alembic current
# Or against the Compose network:
docker compose run --rm migrate
```

## M3 demo data

```powershell
uv run python -m scripts.generate_dataset
uv run python -m scripts.seed_demo
uv run python -m scripts.replay_events
```

The default seed only writes two local accounts. It reuses saved verified mappings
when available and preserves existing mappings on offline reruns. For the real
HubSpot demo, run `uv run python -m scripts.seed_demo --hubspot` once. This reuses
the existing M1 company/contact/task as the comparison account, and creates/reuses
a separate company/contact for the positive account. Add `--owner-id YOUR_OWNER_ID`
if needed. This command makes live CRM writes but sends no email or Slack message.
Keep its `.local/demo-hubspot.json` state file for reruns.

Both accounts start on Free with three accepted members. Each gets three pending
invitations and two separate export-limit friction occasions. The comparison has
an existing HubSpot task; the new positive account is not given a sales task by
the seed. M4 will implement the recommendation/suppression decisions.

Replay submits 12 unique events plus one deliberate duplicate. A fresh run reports
12 accepted and 1 duplicate; reruns report 13 duplicates. Event IDs and timestamps
are fixed, with demo `as_of=2026-12-06T18:00:00Z`. Later signal evaluation should
use this timestamp when replaying this saved demo rather than today's date.

The generator writes 20 development and 40 held-out snapshots under `eval/`.
These stay offline and have no generated labels. Follow [eval/README.md](eval/README.md)
to supply human labels before evaluation. Do not tune using held-out predictions.

## Tests

Start PostgreSQL, prepare the dedicated test database, then run tests:

```powershell
docker compose up -d db
uv run python -m scripts.setup_test_db
uv run python -m pytest
```

`DATABASE_URL_TEST` must identify a separate PostgreSQL database whose name ends
in `_test`. The setup script creates it if missing and does not reset existing
data. Tests apply migrations there, then roll back each test's transaction.
The concurrent-request test needs independently committed transactions, so it
creates and removes only its own randomly identified account/event rows. The
upgrade/downgrade test uses a temporary schema inside a rolled-back test transaction.
No test calls live HubSpot, Slack, or LLM APIs.

Run `uv run python -m pytest tests/test_hubspot_spike.py tests/test_slack_spike.py`
for just the M1 tests without PostgreSQL. Missing database access fails M2 tests
instead of silently substituting SQLite or skipping ingestion verification.

See [the project plan](docs/Sales_Signal_Agent_Project_Plan.md) and
[the implementation milestones](docs/IMPLEMENTATION_PLAN.md).
