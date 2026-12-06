# Sales Signal Agent - Project Plan

Updated: December 6, 2026.

## Goal and scope

Build a working, credible portfolio project that supports the user's resume story:
product-usage signals become HubSpot sales tasks, account briefs, and outreach
drafts, with a Slack approve/edit/reject workflow and measured results.

This plan replaces the earlier detailed engineering scope. Favor the shortest
implementation that demonstrates that story. Production infrastructure and
optional features are not completion requirements. Keep working M0-M2 code;
do not spend time removing it or expanding unused infrastructure.

## The demo

Use a fictional collaboration SaaS, WorkspaceFlow. Free supports 3 accepted
members and 10 exports per calendar month; Team supports 20 members and 100
exports. These are demo assumptions. Do not invent prices.

1. Replay product events for a seeded account with repeated export-limit blocks
   or invitations exceeding its current seat allowance.
2. Read the mapped company/contact and enough HubSpot context to avoid redundant
   outreach. Suppress a comparison account with an open task or recent outreach.
3. Produce a short, evidence-backed brief and an email draft using one LLM call.
4. Create one associated HubSpot task containing the brief and draft, and post
   a Slack review request.
5. Approve, edit, or reject in Slack. Store the decision locally and update the
   HubSpot task with the reviewer, time, decision, and final draft when applicable.
6. Show saved evaluation results and a short demo recording.

The HubSpot task is created before approval. Human review controls whether the
outreach draft is ready for manual use. No prospect email is sent automatically.

## Required behavior

- Use the existing Python/FastAPI/PostgreSQL foundation and explicit API clients.
- Support two simple rules: repeated limit friction and team expansion.
- Keep accepted members and pending invitations distinct; repeated identical
  blocked attempts must not inflate the signal.
- Use explicit account/contact/owner mappings; missing context withholds delivery.
- Combine simultaneous signals into one account recommendation.
- Check for an existing project task before creating another; ordinary reruns
  should reuse the saved task ID.
- Validate the LLM's structured output and evidence IDs. Use only supplied facts
  and the product catalog. Withhold invalid output instead of delivering it.
- Verify Slack signatures and configured reviewer identity. Accept one terminal
  decision per displayed draft version; opening an edit modal is not approval.
- Preserve review decisions across a restart. A CRM writeback failure must not
  erase the local decision; allow a simple explicit retry.
- Keep credentials out of source control and the demo.

Use a one-shot worker to drive the demo. Simple explicit errors and manual
reruns are sufficient. Do not claim exactly-once external delivery. If a create
may have succeeded but its response is lost, inspect the CRM before rerunning.

## Evidence for the resume

The proposed 58% to 85% precision, 77% recall, and 6.5 to 2 minute preparation time
are targets, not established results. Report actual measured numbers.

- Prepare 20 development snapshots and 40 held-out snapshots with product facts
  and frozen CRM context. No separate 200-account dataset is needed.
- Label actionability from the facts before viewing predictions. Use development
  cases for tuning. Freeze held-out labels in Git before evaluating them; do not
  change them or tune on held-out outputs to achieve a desired score.
- Run rules only, rules plus CRM gates, and the full LLM workflow on the same
  held-out set. Save predictions, TP/FP/FN/TN, precision, recall, model, prompt
  version, and dataset version. Count opportunities missed by the rules in recall.
- Identify the cases as synthetic and author-labeled if that is how they were
  created. Forty cases demonstrate behavior, not broad sales effectiveness.
- Attribute qualification gains to the components that actually produce them.
  AI drafting can still be valuable if CRM gates account for most precision gains.
- Audit generated briefs/drafts against their inputs and record real failures.
- Time at least 10 matched account-review/preparation tasks split across manual
  and assisted conditions. Randomize assignment, include editing time, and avoid
  showing a reviewer the same account twice. Report median times, condition
  counts, and an author-run limitation if applicable.

Keep this evaluation in a few scripts and saved files. No evaluation platform,
claim-by-claim CSV generator, labeling UI, or hash-enforcement tooling is required.

## Deferred unless needed for the demo

- Persisted delivery-job processor, distributed job claiming, automatic timeout
  reconciliation, elaborate retries, and failure dashboards.
- Cloud deployment, load testing, multiple reviewers, multi-tenant OAuth,
  automatic deal creation, or prospect email delivery.
- Domain consolidation, real customer data ingestion, vector databases, agent
  frameworks, multiple model providers, and prompt optimization pipelines.
- Extra admin APIs, dashboards, and large synthetic datasets.

Existing tables or spike safeguards can remain. Their presence does not make
these deferred systems part of the required build.

## Completion criteria

A reproducible local run demonstrates recommendation, suppression, all three
Slack review outcomes, and CRM decision writeback. Saved results support the
actual resume metrics, with clear limitations. The README explains setup and the
workflow, and a short recording shows it end to end.

See [IMPLEMENTATION_PLAN.md](IMPLEMENTATION_PLAN.md) for the remaining work.
