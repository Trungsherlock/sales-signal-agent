# Sales Signal Agent

A Python/FastAPI service that evaluates product-usage signals with HubSpot account
context. It ingests events, detects expansion signals, suppresses redundant
outreach, and saves evidence-backed account decisions. Integration checks exercise
HubSpot tasks and signed Slack button/modal callbacks.

Opt-in Gemini or OpenAI generation creates a brief and outreach draft in a HubSpot review task.
Slack supports persistent Approve / Edit / Reject decisions with HubSpot writeback. No precision,
recall, or preparation-time improvements have been measured.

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

The Compose worker checks database connectivity on each polling cycle. Run the
one-shot command below for account evaluation. PostgreSQL data persists in
a named Docker volume when containers are stopped.

## Python development

Install uv; Python 3.12 is selected by `.python-version`.

```powershell
uv sync --locked
docker compose up -d db
uv run alembic upgrade head
uv run uvicorn app.main:app --reload
```

In another terminal, `uv run python -m app.worker --once` evaluates local accounts
against current HubSpot context. Run `uv run ruff check .` and `uv run ruff format --check .` for lint
and formatting.

Configure credentials before running integration checks. Configure comma-separated Slack
reviewer IDs in `SLACK_REVIEWER_IDS`. Secrets belong in the ignored `.env` file.
The product catalog is fictional and contains no pricing.

## Integration checks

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
commands make live API calls; the tests below do not. Integration checks need no LLM API credit.

## Event ingestion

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
stored; signal evaluation applies event-time windows.

An account must exist before events are accepted. There is no public
account-creation endpoint; use the demo seed below.

The migration creates `accounts`, `events`, `signal_runs`, `recommendations`,
`reviews`, and `delivery_jobs`. Assessment, review, generation, and delivery status
are separate fields with database checks. PostgreSQL enforces one awaiting review
per account, one decision per recommendation/draft version, and one job per
recommendation/destination/operation. The worker currently records signal decisions; it does
not generate recommendations or execute delivery jobs.

For an explicit migration check:

```powershell
uv run alembic current
# Or against the Compose network:
docker compose run --rm migrate
```

## Demo data

```powershell
uv run python -m scripts.generate_dataset
uv run python -m scripts.seed_demo
uv run python -m scripts.replay_events
```

The default seed only writes two local accounts. It reuses saved verified mappings
when available and preserves existing mappings on offline reruns. For the real
HubSpot demo, run `uv run python -m scripts.seed_demo --hubspot` once. This reuses
the integration-check company/contact/task as the comparison account, and creates/reuses
a separate company/contact for the positive account. Add `--owner-id YOUR_OWNER_ID`
if needed. This command makes live CRM writes but sends no email or Slack message.
Keep its `.local/demo-hubspot.json` state file for reruns.

Both accounts start on Free with three accepted members. Each gets three pending
invitations and two separate export-limit friction occasions. The comparison has
an existing HubSpot task; the new positive account is not given a sales task by
the seed. The signal worker evaluates recommendation eligibility and suppression.

Replay submits 12 unique events plus one deliberate duplicate. A fresh run reports
12 accepted and 1 duplicate; reruns report 13 duplicates. Event IDs and timestamps
are fixed, with demo `as_of=2026-12-06T18:00:00Z`. Signal evaluation should
use this timestamp when replaying this saved demo rather than today's date.

The generator writes 20 development and 40 held-out snapshots under `eval/`.
These stay offline and have no generated labels. Follow [eval/README.md](eval/README.md)
to supply human labels before evaluation. Do not tune using held-out predictions.

## Signal and context demo

```powershell
uv run python -m app.worker --once --as-of 2026-12-06T18:00:00Z
# Evaluate just one seeded account:
uv run python -m app.worker --once --as-of 2026-12-06T18:00:00Z --account acct_northstar
```

For the seeded data, Northstar returns `candidate / eligible_for_assessment`.
The comparison returns `suppressed / existing_open_task`. Both usage signals
become one account decision. The worker saves facts, evidence IDs, the retrieved CRM
snapshot, and gate outcomes in `signal_runs`. Creating a task and draft requires
the explicit generation flag described below. This command sends no Slack messages.
Run the evaluation in Docker:

```powershell
docker compose exec worker python -m app.worker --once --as-of 2026-12-06T18:00:00Z
```

The rules use the 7-day half-open window `[as_of - 7 days, as_of)`, collapse
same-user/feature limit hits within 60 minutes of the previous hit, and count
distinct invitations separately from accepted members. Membership is derived
from the baseline and joins; pending invitations are not described as joined users.
Policy thresholds live in `config/signals.yaml`.

The worker reads the mapped company/contact/owner and associated tasks, deals,
and notes, including contact-only associations. Known project tasks are read by
saved ID. Recent-contact suppression uses the company/contact `notes_last_contacted`
property, a conservative summary that includes logged calls, meetings, and
conversations as well as email; it is not proof of all outbound sales activity.
See [HubSpot's last-contacted definition](https://knowledge.hubspot.com/properties/hubspot-crm-default-company-properties).
Blank values mean no contact is recorded in that retrieved summary. Failed CRM
reads or missing mappings withhold delivery as `needs_context`. Deals with an
unknown closed status are conservatively treated as active.

An awaiting review or a review within the 7-day cooldown blocks another candidate.
After cooldown only fresh qualifying evidence since the decision counts. A run
with `--as-of` replays product-event time but reads **current** CRM state; use the
frozen evaluation snapshots for historical comparisons. `--poll` stays idle apart
from readiness checks so the demo does not repeatedly fetch the CRM.

Development-only predictions (no CRM/LLM API calls):

```powershell
uv run python -m scripts.evaluate --variant rules
uv run python -m scripts.evaluate --variant rules_gates
# Once all 20 human development labels are ready:
uv run python -m scripts.evaluate --variant rules --labels eval/labels_dev.jsonl --labeling-info eval/labeling_dev.json
```

Predictions, metrics, and input hashes are saved in dated folders under `eval/results/dev/`.
Without labels, precision and recall are explicitly unscored. With complete
labels, the script reports TP/FP/FN/TN and includes opportunities missed by the
candidate rules in recall. The development command refuses held-out filenames to keep
those cases separate from development. No LLM qualification gain is claimed by these two baselines.

## Generate a review task

For Gemini, get an API key from [Google AI Studio](https://aistudio.google.com/apikey)
and set these values in `.env`:

```env
LLM_PROVIDER=gemini
LLM_API_KEY=your-gemini-api-key
LLM_MODEL=gemini-3.5-flash-lite
```

Gemini uses Google's [OpenAI-compatible endpoint](https://ai.google.dev/gemini-api/docs/openai#structured-output)
with the same schema and local validation. To use OpenAI instead, set
`LLM_PROVIDER=openai`, `LLM_MODEL=gpt-4.1-mini`, and an OpenAI API key.
If `LLM_PROVIDER` is omitted, it defaults to `openai` for existing setups.
`LLM_EFFORT` applies only to supported OpenAI reasoning models; Gemini uses its default thinking.
The model must support structured output. API usage is subject to the provider's
pricing and quotas. Existing HubSpot mappings and seeded events
must be ready. Run:

```powershell
uv run python -m app.worker --once --generate --account acct_northstar --as-of 2026-12-06T18:00:00Z
```

One structured request includes account facts, event evidence, the catalog, and
current CRM context. A valid `recommend_review` creates one open task assigned to
the mapped owner and associated with the company and contact. Its body contains
the brief, source event IDs, subject, email draft, and a human-review notice.
No email is sent. A `suppressed` or `needs_context` assessment creates no task.
Invalid fields, unknown evidence IDs, refusals, truncation, and request failures
are withheld. Evidence-ID validation does not prove every sentence is factual;
a person still needs to inspect the draft.

`recommendations` stores the assessment, model, prompt version, timing/token usage,
and task ID. `signal_runs.facts.generation` stores the exact prompt, input snapshot,
and returned output for inspection. Ordinary reruns return the saved task ID without
another model call or task create. The account is reserved before external calls
so concurrent runs and interrupted creates cannot blindly create duplicate tasks.
Generation has a 60-second request timeout; HubSpot calls have a 10-second timeout.
There are no automatic retries or repair calls.

If a run is withheld or interrupted, inspect its `generation_status` and
`generation_error` in `recommendations`, plus the saved generation output. The
reservation intentionally blocks automatic repeats: pending/failed generation
returns `generation_needs_inspection`, while a validated draft awaiting task delivery
or review returns `awaiting_review`.
For a pending/uncertain task create, inspect HubSpot using the saved `SSA-REC-...`
marker before any manual recovery. If the task exists, save its ID on that same
recommendation; do not clear the reservation and create another task blindly.
Slack approval/edit/rejection is available through the review command below.

For Docker, rebuild after code or environment changes, then run the same command:

```powershell
docker compose up --build -d --wait
docker compose exec worker python -m app.worker --once --generate --account acct_northstar --as-of 2026-12-06T18:00:00Z
```

## Review a draft in Slack

Apply the schema update and rebuild the API before posting a review:

```powershell
uv run alembic upgrade head
docker compose up --build -d --wait
```

Keep the existing Slack credentials and authorized reviewer IDs in `.env`. Add
`HUBSPOT_PORTAL_ID`, the numeric account ID shown in your HubSpot browser URL.
The Slack bot needs `chat:write` and must be in `SLACK_CHANNEL_ID`. Enable
Interactivity in the Slack app and point its Request URL at your API's public HTTPS
`/v1/slack/interactions` endpoint (use the existing tunnel for local development).
Both the API and command must use the same database and `.env` settings.

Find the saved recommendation, then post it:

```powershell
uv run python -m scripts.review list
uv run python -m scripts.review post --recommendation YOUR_RECOMMENDATION_UUID
```

This posts the account brief, evidence IDs, subject, email draft, HubSpot account
link, and **Approve / Edit / Reject** buttons to the configured Slack channel.
Rerunning `post` reuses the saved message instead of posting another one.

- **Approve** saves the displayed draft as `approved`.
- **Edit** opens a prefilled subject/draft modal. Submit saves changed text as
  `edited_approved`, or unchanged text as `approved`. Closing it saves no decision.
- **Reject** opens a modal with an optional reason, then saves `rejected` on submit.

The signed endpoint checks the workspace and reviewer allowlist. Buttons are tied
to the saved message and draft version. A conditional database update and the
unique review-version constraint allow one decision; duplicate clicks and stale
drafts cannot overwrite it. Original generated text stays on the recommendation;
the review stores the approved final subject/draft or rejection reason, reviewer,
and timestamp. Draft editing is limited to a 200-character subject and 3000-character body.

The decision is committed before HubSpot writeback. After acknowledging Slack,
the API updates the existing task body with the outcome and approved text (or the
rejection reason), then replaces the Slack buttons with the saved status. It checks
the task's recommendation marker before overwriting the body and leaves the task's
status unchanged for manual follow-up. No email is sent.

Inspect delivery results and retry a saved decision explicitly:

```powershell
uv run python -m scripts.review list
uv run python -m scripts.review retry --review YOUR_REVIEW_UUID
```

`reviews.hubspot_synced_at`, `hubspot_error`, and `slack_error` retain delivery
results across restarts. Retry uses the saved decision and final text; it cannot
change a review. Already successful HubSpot updates are skipped, while a failed
or interrupted update can be safely repeated with the same body. Slack status
updates are also repeatable. Retry exits unsuccessfully if delivery still fails.

Writeback runs in the API process after acknowledgement; restarting it can interrupt
delivery. There is no background retry service or guaranteed delivery. A decision
committed just as the callback times out may also need the explicit retry command.
Uncertain Slack message posts are blocked using `recommendations.slack_delivery_error`.
Inspect the channel before recovery: if a message exists, save its channel and
timestamp on that recommendation, then clear the error. Only clear an unresolved
post without IDs after confirming no message was created; do not blindly repost.

## Measure the results

The evaluator compares `rules`, `rules_gates`, and `full` on the same account snapshots.
Only `full` calls the configured LLM; it uses the same input builder and validation
as live generation. All CRM context is frozen in the cases. Evaluation never creates
HubSpot tasks, Slack messages, or local recommendations. Provider usage and quotas apply.

Create human labels and labeling metadata before viewing predictions. Follow
[eval/README.md](eval/README.md) for the label format, frozen held-out run, factual
audit, and timing procedure. Then run a development comparison:

```powershell
uv run python -m scripts.evaluate --variant all --labels eval/labels_dev.jsonl --labeling-info eval/labeling_dev.json
```

Each run saves all three confusion matrices and precision/recall in `comparison.json`,
plus per-case predictions, mismatches, model inputs/output, factual-review templates,
and dataset/rules/model/prompt provenance. Invalid/refused/truncated model responses
are withheld and count as negative predictions; rule misses remain in recall.
Existing output directories are never overwritten. Without human labels, metrics
stay explicitly unscored. Frozen held-out labels and a recorded Git commit are required
for `--split heldout`; the commit reference is user-attested, not verified automatically.

Timing uses 20 separate fictional accounts assigned to 10 approximate matched pairs,
one manual and one assisted task per pair, in randomized order. The terminal timer
includes final editing. No reviewer sees the same account twice. Summary medians
are withheld until all assigned tasks are recorded. Generated cases and test fixture
timings are not measured improvements. Synthetic scenarios and an author-run study
limit the claims that can be made from the results.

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
for integration-check tests without PostgreSQL. Missing database access fails ingestion tests
instead of silently substituting SQLite or skipping ingestion verification.
