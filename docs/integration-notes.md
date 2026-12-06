# M1 integration setup and evidence

Implementation date: December 5, 2026. Official API documentation was checked on
this date. **Both live integration checks passed on December 5, 2026 (America/Chicago).**
HubSpot readback is recorded in the local evidence file; the user confirmed the
Slack button → modal → submission round trip. Automated tests use fake HTTP
responses and are separate from this live verification.

## HubSpot

Use a dedicated demo CRM or developer test account. For a new credential, go to
**Development → Keys → Service keys → Create service key**, name it, and add the
scopes below. Existing legacy private app tokens can also be used; creation of
new legacy private apps ended October 26, 2026. Put the bearer credential in the
ignored `.env` file as `HUBSPOT_ACCESS_TOKEN`. Do not use a production sales account.
Set `HUBSPOT_API_VERSION=2026-09` and `DEMO_MODE=true`.

Select these object scopes where offered by your app configuration:

- `crm.objects.companies.read` and `crm.objects.companies.write`
- `crm.objects.contacts.read` and `crm.objects.contacts.write`
- `crm.objects.tasks.read` and `crm.objects.tasks.write`, if offered
- `crm.objects.owners.read`
- `crm.objects.deals.read` for the later context gate (not exercised by M1)

Task scopes were not offered during this setup. The live spike nevertheless
passed with the configured credential; do not add unrelated permissions just to
replace missing task scopes. The exact granted scope list and account tier were
not captured in the local evidence file. For another account, check its applicable
task API permission requirements before granting broader access. HTTP 401 means
authentication failed; HTTP 403 usually needs a scope/permission check. Do not
fall back to older endpoints silently.

```powershell
uv sync --locked
uv run python -m scripts.spike_hubspot --list-owners
uv run python -m scripts.spike_hubspot --owner-id YOUR_OWNER_ID
```

Use the returned **owner ID**, not the HubSpot user ID. An account with exactly
one active owner can omit `--owner-id`. The write command creates/reuses the
fictional Northstar demo company/contact, associates them, creates one open task
associated to both, updates its body, and verifies owner, status, body, and
associations by reading them back. It sends no email.

Successful results are saved to `.local/hubspot-spike.json` with record IDs,
discovered association types, task status, API version, and `verified_at`. Rerun
with the same state file to reuse records. Keep this file when restarting. Do not
reuse it against another HubSpot account or run concurrent spike processes.

The script stops after uncertain creates. If a task create loses its response,
a subsequent run adopts exactly one associated task matching its saved marker.
If none or several are found, it requires inspection instead of blindly creating
again. For an unresolved company/contact create, it first searches the fictional
identity; if still unresolved, inspect the CRM before recovering the relevant ID
in the state file and clearing `pending_create`. Search indexing may lag. Never
delete the state just to bypass an uncertain outcome. Confirmed HTTP errors are
also left for inspection; this spike is intentionally conservative.

These endpoints use `https://api.hubapi.com`:

| Operation | Method and path |
| --- | --- |
| Owners | `GET /crm/owners/2026-09` |
| Identity lookup | `POST /crm/objects/2026-09/{companies\|contacts}/search` |
| Create company, contact, task | `POST /crm/objects/2026-09/{objectType}` |
| Read records / task | `GET /crm/objects/2026-09/{objectType}/{id}` |
| Update task body | `PATCH /crm/objects/2026-09/tasks/{id}` |
| Discover association types | `GET /crm/associations/2026-09/{from}/{to}/labels` |
| Associate existing records | `PUT /crm/objects/2026-09/{from}/{id}/associations/{to}/{id}` |
| Reconcile task marker | `GET /crm/objects/2026-09/companies/{id}/associations/tasks`, then read those tasks |
| Verify task's contact | `GET /crm/objects/2026-09/tasks/{id}/associations/contacts` |

Association IDs are discovered in the correct direction for contacts → companies,
tasks → companies, and tasks → contacts. No numeric IDs are hard-coded.
Pagination follows `paging.next.after` for owners and associations. The spike uses
task status `NOT_STARTED`, type `TODO`, and a UTC due date one day ahead. The task
guide documents `NOT_STARTED` and `COMPLETED`; the actual created status is checked
on readback. There are no automatic HTTP retries or deletions in M1.

References: [API version](https://developers.hubspot.com/docs/api-reference/latest/overview),
[service keys](https://developers.hubspot.com/docs/apps/developer-platform/build-apps/authentication/account-service-keys),
[legacy private apps](https://developers.hubspot.com/docs/apps/legacy-apps/private-apps/overview),
[tasks](https://developers.hubspot.com/docs/api-reference/latest/crm/activities/tasks/guide),
[task creation](https://developers.hubspot.com/docs/api-reference/latest/crm/activities/tasks/create-task),
[owners](https://developers.hubspot.com/docs/api-reference/latest/crm/owners/guide),
[association definitions](https://developers.hubspot.com/docs/api-reference/latest/crm/associations/associations-schema/guide),
[record associations](https://developers.hubspot.com/docs/api-reference/latest/crm/associations/associate-records/guide).

## Slack

1. Create an app in a demo workspace at [Slack app management](https://api.slack.com/apps).
   Choose **Pick features** when shown the app creation options.
2. Under **OAuth & Permissions**, add the bot scope `chat:write`, install the app,
   and copy the bot token to `.env` as `SLACK_BOT_TOKEN`.
3. Under **Basic Information → App Credentials**, copy the signing secret to
   `SLACK_SIGNING_SECRET`.
4. Create a demo channel and invite the app. Copy its channel ID into
   `SLACK_CHANNEL_ID`. Set `SLACK_TEAM_ID` to the workspace ID (the `T...` value in
   Slack's browser URL). Copy your member ID from your profile menu into
   `SLACK_REVIEWER_IDS`; separate multiple approved reviewer IDs with commas.
5. Rebuild/recreate the API after changing `.env`; Compose does not reread it in
   an existing container. Install ngrok if needed, create an ngrok account, and
   copy your authtoken from its dashboard. Configure it locally (never commit the
   token). Then start the API and a development HTTPS tunnel:

```powershell
ngrok config add-authtoken YOUR_NGROK_AUTHTOKEN
docker compose up --build -d --wait
ngrok http 8000
```

   If ngrok reports `ERR_NGROK_4018`, configure a valid account authtoken. If it
   reports `ERR_NGROK_121`, run `ngrok update` or install the current agent from
   [ngrok downloads](https://ngrok.com/download). In this setup, version 3.3.1 was
   rejected with a minimum required version of 3.30.0; updating resolved it.
6. Under **Socket Mode**, disable Socket Mode so Slack exposes the HTTP Request
   URL field. Under **Interactivity & Shortcuts**, turn Interactivity on and set Request URL
   to `https://YOUR-TUNNEL-DOMAIN/v1/slack/interactions`. Save it. An incoming
   webhook alone cannot receive button or modal interactions. Event Subscriptions
   and slash commands are not needed for this spike.
   Use the current ngrok HTTPS forwarding domain and include the full callback
   path. A URL pointing only to the domain root returned HTTP 404 during setup;
   adding `/v1/slack/interactions` resolved it.
7. Check authentication, then post the test message:

```powershell
uv run python -m scripts.spike_slack --check
uv run python -m scripts.spike_slack
docker compose logs -f api
```

8. In Slack, click **Open test modal**, then **Confirm**. API logs should show
   `M1 Slack modal opened` and `M1 Slack modal submitted` for the saved run ID.
   Keep the tunnel and API running during the test.

`auth.test` verifies that the bot token belongs to the configured workspace.
`chat.postMessage` posts the button. A signed `block_actions` callback opens the
modal with `views.open`, using its short-lived `trigger_id`. A signed
`view_submission` callback clears it. The handler limits the modal call to 2.2
seconds, leaving room for Slack's 3-second acknowledgement deadline. It verifies
the raw-body HMAC, rejects timestamps more than five minutes away, and checks
the workspace and reviewer before making external calls. Missing configuration
or `DEMO_MODE=false` disables the spike callback.

Only the M1 button/modal IDs are supported here. No review is persisted, and
replayed clicks may try the one-use Slack trigger again. Persistent decision
deduplication, edit/reject forms, and CRM writeback belong to M8.

`.local/slack-spike.json` records the run ID, channel, and message timestamp. The
script refuses to post again using an existing state file, including an uncertain
attempt; inspect the channel before using a new `--state` path. Do not count a
posted message as a completed button/modal round trip. If the tunnel URL changes,
update the app's Request URL.

References: [posting](https://docs.slack.dev/reference/methods/chat.postMessage/),
[request verification](https://docs.slack.dev/authentication/verifying-requests-from-slack/),
[interactions](https://docs.slack.dev/interactivity/handling-user-interaction/),
[modal opening](https://docs.slack.dev/reference/methods/views.open/),
[modal trigger lifetime](https://docs.slack.dev/surfaces/modals/).

## Verification record

Live results below combine saved local evidence with the user's confirmation
that all steps passed. The Slack state file proves posting, while the completed
modal round trip was confirmed by the user; logs were not independently inspected
during this documentation update. Earlier automated check results are retained
from the implementation record and were not rerun for this documentation edit.
Never put tokens, signing
secrets, trigger IDs, or full callback payloads in this document.

| Evidence | Current result |
| --- | --- |
| Automated HTTP/security/recovery tests | 24 passed; no live API calls |
| Lint and formatting | Passed |
| Rebuilt API, worker, and database | Running; `/readyz` returned `ready` |
| Callback before credentials are configured | HTTP 503 verified in the API container |
| HubSpot account tier and authentication route | Bearer credential worked; tier and exact credential type not recorded |
| HubSpot scopes confirmed in that account | Configured permissions sufficient for M1; task scopes unavailable in setup UI; exact granted list not recorded |
| API version exercised live | `2026-09`, recorded in `.local/hubspot-spike.json` |
| Company/contact/task/owner IDs | Recorded in `.local/hubspot-spike.json`; kept local |
| Discovered association IDs in each direction | Contacts → companies: 279; tasks → companies: 192; tasks → contacts: 204; all `HUBSPOT_DEFINED` |
| Task creation + update + readback | Passed; status `NOT_STARTED`; verified at `2026-12-06T05:29:16.598522+00:00` (December 5, 11:29 p.m. CST) |
| Slack workspace/app configured | Passed authentication/workspace check per user; message saved with `post_status=posted` |
| Slack button → modal → submission | Passed per user confirmation; run `SSA-M1-8124090c5f2c4818a70400622401e685`; posting evidence in `.local/slack-spike.json` |
| Free-tier limitations encountered | No blocking account-tier limitation reported for these M1 checks; broader limits not tested. ngrok authentication/version and Slack callback configuration issues were resolved as described above |

M1 live integration verification is complete based on the saved HubSpot readback
and the user's confirmation of the successful Slack round trip. This verifies
the M1 spike only; persistent reviews and CRM writeback remain later milestones.
