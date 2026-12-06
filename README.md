# Sales Signal Agent

A portfolio project that turns product-usage signals into human-reviewed sales
recommendations. **M0 is complete; M1 setup scripts and a signed Slack callback are
implemented, with live integration verification pending.**
Event ingestion, sales reviews, and LLM processing are planned in later milestones.
No performance results have been measured.

## Run locally with Docker

Install Docker Desktop with Linux containers and start it. From PowerShell:

```powershell
if (-not (Test-Path .env)) { Copy-Item .env.example .env }
docker compose up --build -d
docker compose ps
Invoke-RestMethod http://localhost:8000/healthz
Invoke-RestMethod http://localhost:8000/readyz
```

M0 needs no external API keys. The local-only database credentials are configured
in Compose. PostgreSQL is exposed locally on port 55432 to avoid conflicts with
port 5432; containers connect to `db:5432`. `/healthz` reports process liveness; `/readyz` runs `SELECT 1` against
PostgreSQL and returns HTTP 503 when unavailable. API docs: http://localhost:8000/docs.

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
uv run uvicorn app.main:app --reload
```

In another terminal, `uv run python -m app.worker --once` checks worker database
connectivity. Run `uv run ruff check .` and `uv run ruff format --check .` for lint
and formatting. The separate test database will be provisioned with the M2 test
setup; setting `DATABASE_URL_TEST` alone does not create it.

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

```powershell
uv run python -m pytest
```

See [the project plan](docs/Sales_Signal_Agent_Project_Plan.md) and
[the implementation milestones](docs/IMPLEMENTATION_PLAN.md).
