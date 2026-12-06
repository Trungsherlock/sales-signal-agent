# Sales Signal Agent - Implementation Plan

Updated: December 6, 2026. This replaces the earlier weekend engineering plan.
The [project plan](Sales_Signal_Agent_Project_Plan.md) defines the resume-focused
scope. Finish the visible workflow first, then measure it. Do not expand the
infrastructure simply because a table or an earlier plan allows it.

## Current state

| Milestone | Status |
| --- | --- |
| M0 - Local foundation | Complete: Compose, configuration, API health/readiness, worker shell |
| M1 - Integration spikes | Live HubSpot verified and Slack round trip confirmed; see integration notes |
| M2 - Persistence and ingestion | Complete: six tables, Alembic, authenticated ingestion, duplicate checks; 62 tests passed at implementation |
| M3 - Demo seed and evaluation inputs | Implemented: live HubSpot mappings, local seed/replay, 20 dev + 40 held-out snapshots; human labels pending |
| M4 - Rules and context checks | Complete: live candidate/suppression demo, saved signal runs, development scoring command; 84 tests pass |
| M5 - LLM and HubSpot vertical slice | Complete: Gemini assessment and associated HubSpot task verified live; rerun reused task ID |
| M6 - Slack review and CRM writeback | Complete: saved decisions, edit/reject modals, version/message checks, direct writeback and retry; user confirmed all three outcomes live |
| M7 - Measure results | Evaluation and timing tools implemented; 140 tests pass; unscored dev baselines and separate randomized timing tasks saved; human labels, factual audit, frozen held-out run, and real timings pending |
| M8 - README, demo, and resume bullets | Documentation prepared: concise README, operations reference, two-minute walkthrough, evidence-backed resume wording; actual video and measured resume metrics remain pending |

Do not redo M0-M2. Keep existing tests and safeguards. For M1, use the existing
scripts and [integration notes](integration-notes.md); record actual live results
when available. Do not block offline M3 work while account setup is pending.

## M3 - Small dataset and demo seed

Build only the data needed for the demo and evaluation:

- One script to seed Northstar and a comparison account into PostgreSQL. Use the
  existing M1 HubSpot demo IDs where suitable; otherwise seed only the necessary
  fictional demo records. Keep explicit company/contact/owner mappings.
- A small replay command that posts product events, including a deliberate
  duplicate. Include a positive case and a suppressed case.
- Prepare 20 development and 40 held-out account snapshots with fixed timestamps,
  product events, membership baselines, and frozen CRM context. Separate account
  IDs across splits; generate facts, not labels.
- Manually label the development cases. Label held-out cases without predictions
  visible and freeze them in Git before held-out evaluation. If the AI helps
  author cases, do not treat its generated expected labels as independent truth.

Done when: the demo seed/replay is repeatable, the comparison cases are clear,
and the small evaluation inputs are ready. Do not generate 200 background accounts
or build a labeling tool.

## M4 - Rules and context checks

Use small testable functions for event windows, membership, and the two rules.
Use a fixed `as_of` for reproducibility. Collapse repeated blocked attempts by
user/feature, count distinct invitations, and distinguish pending from joined.

Read the known HubSpot records. Suppress existing tasks/recent recorded outreach;
withhold recommendations if mappings or necessary context are missing. Check that
the catalog actually offers a relevant improvement. Reuse saved project task IDs
and prevent a rejected recommendation from immediately reappearing on a rerun.

Done when: the positive account is a candidate, the comparison account is
suppressed, and rules-only predictions can be scored on development cases.

## M5 - LLM and HubSpot vertical slice

Use one configured provider and one structured assessment/brief/draft call.
Include the product catalog, account facts, event evidence, and CRM snapshot.
Treat CRM/event text as data. Validate action, required draft fields, and evidence
IDs; invalid output is withheld with a clear error. At most one repair attempt
is enough. Save the model, prompt version, inputs, and result.

Have the one-shot worker create one associated HubSpot task and save its ID.
Reuse that ID on ordinary reruns. Keep explicit timeouts; stop for inspection on
an uncertain create instead of building an automatic reconciliation system.

Done when: one command turns seeded events into a real HubSpot task containing a
supported brief and outreach draft. No delivery-job processor is required.

## M6 - Slack review and CRM writeback

Extend the existing signed callback and Slack client:

- Post the brief, draft, HubSpot link, and Approve/Edit/Reject buttons.
- Open a prefilled edit modal; submit changed text as `edited_approved`, or
  unchanged text as `approved`. An abandoned modal creates no decision.
- Record rejection, with an optional short reason.
- Use the existing review-version constraint and a simple compare-and-set to
  accept one decision per displayed version. Keep signature/reviewer checks.
- Save the local review before updating HubSpot. A direct bounded writeback after
  acknowledging Slack is sufficient; retain failure information and provide an
  explicit retry command if writeback fails.
- Update the task with the decision, reviewer, timestamp, and approved final draft.
  Keep the task open for manual follow-up. Update the Slack message to show status.

Done when: all three outcomes work live and a saved decision survives restart.
A full outbox, automatic background retry service, and exhaustive failure matrix
are deferred. Do not claim guaranteed delivery for work scheduled only in memory.

## M7 - Measure results

Use one offline evaluation script over the frozen cases. Compare rules, rules
plus CRM gates, and the full workflow. Save predictions and confusion-matrix
counts with precision/recall; show undefined metrics explicitly. Store model,
prompt, rules, and dataset versions. Keep held-out cases out of further tuning.

Manually check generated facts and note failure examples. Conduct the small
matched timing experiment described in the project plan, including actual edit
work. Identify author-run/synthetic limitations. Report results even if they miss
the initial targets. Do not rerun/tune until a desired resume number appears.

Done when: saved evidence supports honest precision/recall and time-saving claims.
No audit-sheet generator or metrics dashboard is required.

## M8 - README, demo, and resume bullets

Document the actual workflow and local setup. Record a roughly two-minute demo
showing a recommendation, a suppressed account, and Slack review/CRM writeback.
Use measured results in the final resume bullets and explain evaluation limitations.

Done when: someone can reproduce the local demo and understand what was measured.
Cloud hosting and a frontend are not required.

## Working rules

Keep the existing Python 3.12, FastAPI, PostgreSQL/SQLAlchemy/Alembic, HTTPX, uv,
and Ruff setup. Configure an available LLM model when M5 is implemented rather
than prescribing an unverified model name now.

Add focused tests for business logic, duplicate prevention, output validation,
and review persistence. Run relevant existing checks when changing those paths.
Do not add abstractions, dependencies, test suites, or operational machinery that
do not help complete the workflow or substantiate its results.

Milestone numbers after M3 have changed: this sequence supersedes the old M4-M10
schedule. In particular, the old delivery-jobs milestone is no longer required.
