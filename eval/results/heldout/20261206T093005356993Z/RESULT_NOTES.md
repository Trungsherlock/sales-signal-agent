# First frozen held-out run

Frozen implementation and labels commit: `646e69c0a0a31cb1ceb97f67932cad0bd9d5bdf8`.

All 40 synthetic held-out cases were labeled from raw facts before viewing
predictions. Label provenance is AI-assisted (Codex); these labels are not
independent human ground truth. Cases share scenario families with development.

The evaluation command was invoked once. Its configured transient-error policy
allowed two connection attempts per LLM assessment. All 17 gated candidates failed
with `gemini connection failed after 2 attempt(s).` No successful LLM assessments
were available, so this run cannot establish full-model decision quality.

| Variant | Precision | Recall | TP | FP | FN | TN |
| --- | --- | --- | --- | --- | --- | --- |
| Rules | 20.7% | 100% | 6 | 23 | 0 | 11 |
| Rules + gates | 35.3% | 100% | 6 | 11 | 0 | 23 |
| Full (connection failures) | Undefined: no positives | 0% | 0 | 0 | 6 | 34 |

The full variant withheld all 17 candidates because generation failed. Its zero
false positives must not be presented as a quality improvement. No generated
briefs or drafts were available for factual audit. Baseline metrics describe
agreement with the saved AI-assisted labels on this synthetic set only.

The first-run artifacts are retained unchanged. No post-run tuning or relabeling
was performed. Any future repeat must disclose this failed-connectivity run and
use the same frozen inputs for a comparable evaluation.
