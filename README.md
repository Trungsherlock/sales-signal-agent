# Sales Signal Agent

A GTM agent that turns product-usage events into HubSpot sales tasks, account
briefs, and outreach drafts, with a human review step in Slack.

**Python 3.12 | FastAPI | PostgreSQL | SQLAlchemy/Alembic | HubSpot API | Slack API | Gemini/OpenAI**

The live Gemini -> HubSpot -> Slack workflow has been exercised, including
Approve, Edit, and Reject. Synthetic classification agreement, automated API latency,
and output validity have been measured. Reference labels were AI-authored; these
results do not establish independent human accuracy or human preparation-time savings.

## How it works

```mermaid
flowchart LR
    A[Product events] --> B[FastAPI / PostgreSQL]
    B --> C[Usage rules and CRM checks]
    H[HubSpot context] --> C
    C --> D[LLM assessment, brief and draft]
    D --> E[HubSpot review task]
    E --> F[Slack: Approve / Edit / Reject]
    F --> G[Saved review and HubSpot writeback]
```

- Detects repeated export-limit friction and team invitations exceeding plan seats.
- Collapses repeated attempts and distinguishes pending invitations from joined members.
- Suppresses redundant outreach for open tasks, active deals, recent recorded contact,
  and review history; missing context withholds a recommendation.
- Validates structured LLM actions, required draft fields, and evidence IDs.
- Creates an associated HubSpot task and reuses saved IDs on ordinary reruns.
- Verifies Slack signatures, workspace, reviewer, message, and draft version.
- Persists one review decision before CRM writeback, with explicit delivery retry.

The task is created before human approval. Approval marks the draft ready for
manual use; this application sends no prospect email. The product catalog and
demo accounts are fictional.

## Start locally

Install Docker Desktop with Linux containers and uv. From PowerShell:

```powershell
uv sync --locked
if (-not (Test-Path .env)) { Copy-Item .env.example .env }
docker compose up --build -d --wait
Invoke-RestMethod http://localhost:8000/readyz
```

API documentation: <http://localhost:8000/docs>. PostgreSQL uses host port **55432**;
containers connect to `db:5432`. Compose applies migrations before starting the API
and worker. Data survives ordinary container restarts.

Local health checks need no external keys. For the live workflow, configure
HubSpot, Slack, and a supported LLM provider in `.env` using the
[integration setup guide](docs/integration-notes.md) and
[operations guide](docs/operations.md). Gemini configuration:

```env
LLM_PROVIDER=gemini
LLM_API_KEY=your-gemini-api-key
LLM_MODEL=gemini-3.5-flash-lite
```

Set `HUBSPOT_PORTAL_ID` to the numeric account ID in your HubSpot browser URL.
Set Slack's **Interactivity & Shortcuts ? Request URL** to your current public
HTTPS tunnel URL plus `/v1/slack/interactions`. Keep the tunnel running.
Recreate containers after changing `.env` with `docker compose up -d --wait`.

## Run the demo

These commands use configured external services and may incur LLM usage charges:

```powershell
uv run python -m scripts.seed_demo --hubspot
uv run python -m scripts.replay_events
uv run python -m app.worker --once --generate --account acct_northstar --as-of 2026-12-06T18:00:00Z
uv run python -m scripts.review list
uv run python -m scripts.review post --recommendation YOUR_RECOMMENDATION_UUID
```

Use the recommendation UUID returned by `list`. Open Slack, review the brief and
draft, and Approve, Edit, or Reject. Inspect the existing HubSpot task for the
decision, reviewer, timestamp, and approved final draft or rejection reason.

The comparison account demonstrates suppression:

```powershell
uv run python -m app.worker --once --account acct_northstar_existing_task --as-of 2026-12-06T18:00:00Z
```

The seed reuses saved integration records; run the integration setup first on a
fresh machine. The fixed timestamp replays product events while CRM reads use
current state. On an already-reviewed account, cooldown, existing tasks, or old
evidence can correctly suppress another recommendation. Do not clear history to
force another demo. The [two-minute walkthrough](docs/demo.md) covers fresh and
existing-demo recordings, recovery, and what to show.

## Evidence and limitations

| Evidence | Current status |
| --- | --- |
| Gemini assessment and associated HubSpot task | Verified live; rerun reused the saved task ID |
| Slack Approve / Edit / Reject and CRM writeback | User confirmed all three outcomes live |
| Regression suite | 148 tests passed at the latest full run; 3 additional benchmark tests pass |
| Evaluation inputs | 20 development + 40 held-out synthetic account snapshots |
| Synthetic held-out label agreement | Full flow: 85.7% precision, 100% recall on 40 accounts with AI-authored labels |
| Automated API latency | Recovery run: 1.03 s median, 1.516 s p95 across 17 model assessments |
| Valid model outputs | Recovery run: 17/17; original run: 0/17 due to connection failures |
| Human preparation time | Study incomplete; partial timings are not used for time-saving claims |

The [evaluation guide](eval/README.md) explains labeling, frozen evaluation,
factual review, and timing. Saved unscored baselines live under `eval/results/dev/`;
timing inputs and partial records live under `eval/timing/`. Prediction counts are
not accuracy measurements. Synthetic cases share scenario families and cannot
establish broad real-world sales effectiveness.

### Automated benchmark

Summarize existing evaluation logs without making new API calls:

```powershell
uv run python -m scripts.benchmark --run eval/results/heldout/20261206T093005356993Z --run eval/results/heldout/connection-recovery-20261206T175542921159Z
```

Reports under `eval/benchmarks/` retain each run separately, including failures,
gate-skipped accounts, valid-output rate, API attempt counts, and median/p95 recorded
API latency. Failed calls without recorded latency remain in the failure counts.
This is a small synthetic API benchmark, not end-to-end CRM/Slack latency, factual
quality, or human preparation-time savings. The recovery run followed an all-failed
connection attempt; both remain visible. The incomplete human timing study is
preserved but excluded from performance claims.

Model text still needs human factual review. HubSpot last-contacted suppression
uses a recorded summary, not an exhaustive outbound history. CRM writeback runs
after Slack acknowledgement in the API process; use explicit retry after failed
or interrupted delivery. Uncertain creates stop for inspection. There is no
automatic retry processor or guaranteed external delivery. `--poll` performs
readiness checks; account evaluation is one-shot.

[R?sum? wording and evidence requirements](docs/resume.md) distinguish usable
implementation claims from metrics that still need measurement.

## Verify changes

```powershell
uv run python -m scripts.setup_test_db
uv run python -m pytest
uv run ruff check .
uv run ruff format --check .
```

Tests use a separate PostgreSQL database ending in `_test` and mock external APIs.
The [operations guide](docs/operations.md) covers event ingestion, migrations,
provider setup, recovery commands, and the full local workflow.
