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
