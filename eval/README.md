# Small synthetic evaluation set

Run `uv run python -m scripts.generate_dataset` to recreate 20 development and
40 held-out snapshots. Each line is a standalone account, its raw product events,
and frozen CRM context at `2026-12-06T18:00:00Z`. No live CRM is called.

IDs are separate between splits and from the live demo. Records here are fictional
and must never be seeded into HubSpot. Both splits use common scenario families;
this is a synthetic behavior test, not evidence of real-world sales accuracy.
Some cases deliberately contain inconsistent usage/plan facts or conflicting
customer notes so contextual assessment can be tested. The generator supplies
facts, never expected decisions or labels.

## Human labeling still required

Read the 20 development cases and create `labels_dev.jsonl`, one JSON object per
case, with `case_id`, `label` (`actionable` or `not_actionable`), `needs_context`
(boolean), and a short `reason`. An actionable account has a plausible product
need, a relevant plan benefit, a usable contact, and no known reason to avoid
outreach now. Missing context means not actionable for immediate outreach.

Label from the raw facts before viewing detector/model predictions. Do not copy
the rule thresholds into the labeling criteria. If AI assists with labels,
record that explicitly rather than describing the labels as independently human-labeled.

In a separate session, label the 40 held-out cases in `labels_heldout.jsonl` with
the same fields, without seeing predictions. Commit those labels before the first
held-out evaluation. Do not retune on held-out results or change labels to improve
metrics. The generator does not write or overwrite label files.

Record who labeled, when, whether AI assisted, and that the cases were synthetic
alongside the eventual results. No performance claims exist until the evaluation
and timing study are actually run.

## Label files and provenance

Example label shape (replace the example with your own independent judgment):

```json
{"case_id":"dev_001","label":"not_actionable","needs_context":false,"reason":"Your factual reason here"}
```

This example is a format illustration, not a supplied label. Include every case
exactly once. `needs_context=true` means `label=not_actionable` for immediate outreach.
Create `labeling_dev.json` and, separately, `labeling_heldout.json`:

```json
{
  "labeler": "Your name",
  "labeled_at": "2026-12-06T18:00:00Z",
  "ai_assisted": false,
  "notes": "Author-labeled synthetic cases; record actual date and assistance."
}
```

Use the real labeling timestamp. An AI-generated case is synthetic even when its
labels are human-authored. Do not ask the model producing predictions to supply
the supposedly independent labels.

## Compare the three variants

```powershell
# Baselines need no provider calls and can run before labels exist:
uv run python -m scripts.evaluate --variant rules
uv run python -m scripts.evaluate --variant rules_gates
# Development comparison once human labels and provenance are ready:
uv run python -m scripts.evaluate --variant all --labels eval/labels_dev.jsonl --labeling-info eval/labeling_dev.json
```

`full` assesses each gated candidate and allows at most one retry for transient
transport failures or HTTP 408/429/500/502/503/504. Retry waits are at most 10 seconds;
a longer or unrecognized `Retry-After` stops the request for inspection instead of
retrying early. Permanent client errors, refusals, truncation, and invalid output
are not retried. Each response stores attempt history; failures retain safe HTTP
status details without raw provider error bodies. Live generation still defaults
to no automatic retries. The evaluator uses frozen
CRM context, the live prompt/input builder, and the same output validation. It
makes no CRM or Slack calls and writes no database records. Missing labels are
never inferred; unscored runs explicitly report null precision and recall.

Before the final run, finish development tuning, label held-out cases without
predictions visible, and commit cases, labels, labeling metadata, catalog, policy,
and prompt/code. Record that commit's SHA and run:

```powershell
uv run python -m scripts.evaluate --split heldout --variant all --labels eval/labels_heldout.jsonl --labeling-info eval/labeling_heldout.json --frozen-commit YOUR_COMMIT_SHA
```

The commit reference records your freeze attestation; the command does not inspect
Git or verify file contents against that commit. Do not tune after this run or
change labels to improve the score. Report the first frozen result, including misses.
If a run is interrupted, preserve its artifacts and disclose any repeat attempt.

Output goes to a new timestamped `eval/results/<split>/.../` folder. `--output`
can select a new folder but cannot overwrite an existing one. Artifacts include:

- `run.json`: source hashes, dataset version, catalog/policy, provider/model/effort,
  full prompt and version, labeling provenance, recorded freeze commit, run status.
- `comparison.json`: all requested variants' metrics from the same cases/labels.
- Each variant's `predictions.jsonl`, `metrics.json`, and labeled `errors.jsonl`.
- `full/assessments.jsonl`: exact inputs and returned output, including invalid
  output or provider errors. Resolved provider model names are retained per response.

Evidence validation accepts IDs from the supplied events as well as rule-trigger
evidence, so supporting teammate-join events are valid citations. A recommendation
must still cite at least one qualifying signal event. Unknown event IDs remain
invalid. The run manifest records the validation version and retry limit.
- `full/audit_template.jsonl`: empty human-review fields for each generated draft.

Copy the audit template to `audit_completed.jsonl` and review every generated brief
and draft against that case's facts, raw events, CRM snapshot, and catalog. Fill in
`reviewer`, `supported` (true/false), and `notes`, including specific unsupported
claims or other failures. Evidence-ID validation alone does not establish factuality.
Inspect false positives/negatives in `errors.jsonl`; retain concrete failure examples
alongside the results. Report where any gain comes from: CRM gates or LLM assessment.

## Record preparation time

The human timing study is currently incomplete and is not used for performance
claims. Its original assignments and partial records remain preserved. For the
current portfolio, use the automated benchmark below instead of claiming human
time savings. The following procedure remains as a reference for a future study.

Use separate accounts to avoid repeating accounts already studied during labeling.
The timing generator writes 20 new synthetic accounts without changing either
evaluation split. It refuses to overwrite existing timing cases.

```powershell
uv run python -m scripts.generate_dataset --timing-only
uv run python -m scripts.timing prepare
```

The saved `eval/timing/assignments.jsonl` contains 10 approximate workload-matched
pairs, one manual and one assisted condition per pair, in randomized order.
Matching is based on plan, baseline members, event count, task count, and note
count; it does not guarantee equal difficulty. Inspect the study design before
starting, avoid reading individual cases early, and disclose this limitation.
Use a reviewer who has not already seen these accounts. Keep the same reviewer
for both members of each pair when possible.

Prepare assisted materials before the study with the frozen timing snapshots:

```powershell
uv run python -m scripts.evaluate --cases eval/timing/cases.jsonl --variant full --output eval/timing/generated
```

This preparation makes provider calls but remains unscored and uses no sales APIs.
Keep these predictions hidden during manual trials. For a manual trial, use only
the raw account/usage/CRM/catalog and write a final brief/draft (or a factual reason
to withhold outreach). For an assisted trial, use the same raw information plus
its saved assessment/brief/draft, validate the facts, and edit to the same standard.
A withheld or failed assessment still requires account review and a final disposition;
do not drop difficult tasks from either condition.

Follow the saved presentation order. For each trial, run:

```powershell
uv run python -m scripts.timing record --trial trial_XXX --reviewer YOUR_NAME
```

Use the trial ID from the next assignment, not necessarily `trial_001`. Start the
timer before reading the account or generated material, and stop only after final
review and editing. The prompt records actual wall-clock seconds; do not substitute
the target resume times. Keep the final work in a file named after the trial so
quality can be checked. Record deviations with `--notes`. An abandoned timer writes
no measurement. Do not selectively remove slow completed trials.

Assisted drafts are prepared in advance, so this measures review/preparation time
with drafts available, not end-to-end system latency. Provider latency is recorded
separately in assessments. If testing from a cold start, include generation wait in
the timer and report that different protocol explicitly.

```powershell
uv run python -m scripts.timing summarize
```

The summary includes condition counts, median minutes per condition, median paired
savings, and percentage reduction between condition medians. It withholds medians
until all 20 tasks are recorded. Disclose author-run status, prior exposure, sample
size, synthetic/shared scenario families, matching limitations, and observed
quality/factual failures. Report actual results even when they miss the targets.

## Automated API benchmark

```powershell
uv run python -m scripts.benchmark --run eval/results/heldout/20261206T093005356993Z --run eval/results/heldout/connection-recovery-20261206T175542921159Z
```

This reads existing logs and makes no API calls. Each source run is reported
separately with a manifest/output hash, account and gated-candidate counts,
provider attempts, validation success/failure counts, valid-output rate, and
median/p95 recorded API seconds. P95 uses the nearest-rank method. Gate-skipped
accounts are not counted as successful model calls. Failures lacking recorded
latency are excluded only from latency percentiles, not failure rates.

The successful recovery run has 17/17 valid assessments, 1.03-second median API
latency and 1.516-second p95. The original run has 17 connection failures; it is
included explicitly. These are descriptive results from small synthetic batches,
not a general service-level guarantee. Schema/evidence validity is not factual
quality. Human time savings are null in the report; live CRM/Slack work and human
review are outside this latency measurement.
