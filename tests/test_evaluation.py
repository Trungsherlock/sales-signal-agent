import json
from copy import deepcopy

import pytest

from app.integrations.llm import GenerationError
from scripts.evaluate import evaluate, run_evaluation, write_jsonl
from scripts.generate_dataset import generate_timing, make_case
from scripts.timing import prepare, summarize


class Assessor:
    provider, model, effort = "gemini", "test-model", "medium"

    def __init__(self, mode="valid"):
        self.mode, self.calls = mode, 0

    def assess(self, inputs):
        self.calls += 1
        if self.mode == "refusal":
            raise GenerationError("Refused", "refused")
        value = {
            "action": "recommend_review",
            "opportunity_type": "upgrade",
            "reason": "Repeated export friction",
            "why_now": "Blocked exports",
            "subject": "Exports",
            "email_draft": "Would more exports help?",
            "evidence_ids": inputs["candidate_reasons"][0]["evidence_ids"],
            "missing_context": [],
        }
        if self.mode == "invalid":
            value["evidence_ids"] = ["invented"]
        return {"raw": json.dumps(value), "model": self.model, "latency_ms": 10}


def test_full_workflow_calls_only_gated_candidates_and_preserves_misses():
    cases = [make_case(i) for i in (0, 3, 5, 11)]
    llm, audit = Assessor(), []
    results = evaluate(cases, "full", llm, audit.append)
    assert [r["predicted_positive"] for r in results] == [True, False, False, False]
    assert llm.calls == 1
    assert audit[0]["inputs"]["events"]
    assert len(results) == len(cases)


@pytest.mark.parametrize("mode", ["invalid", "refusal"])
def test_invalid_or_refused_outputs_are_negative_and_auditable(mode):
    audit = []
    result = evaluate([make_case(0)], "full", Assessor(mode), audit.append)[0]
    assert result["state"] == "withheld" and result["predicted_positive"] is False
    assert audit[0]["error"]


def test_run_saves_comparable_metrics_and_provenance_without_overwrite(tmp_path):
    cases = [make_case(i) for i in (0, 3, 11)]
    cases_path, labels_path = tmp_path / "cases.jsonl", tmp_path / "labels.jsonl"
    write_jsonl(cases_path, cases)
    write_jsonl(
        labels_path,
        [
            {
                "case_id": c["case_id"],
                "label": "actionable",
                "needs_context": False,
                "reason": "Test fixture, not actual human labels",
            }
            for c in cases
        ],
    )
    info = {"labeler": "test fixture", "labeled_at": "2026-12-06T18:00:00Z", "ai_assisted": False}
    output = tmp_path / "run"
    results = run_evaluation(
        cases_path,
        labels_path,
        ["rules", "rules_gates", "full"],
        output,
        llm=Assessor(),
        labeling_info=info,
    )
    assert results["full"]["tp"] == 1 and results["full"]["fn"] == 2
    assert results["full"]["recall"] == pytest.approx(1 / 3)
    manifest = json.loads((output / "run.json").read_text())
    assert manifest["provider"] == "gemini" and manifest["status"] == "complete"
    assert manifest["cases_sha256"] and manifest["labels_sha256"] and manifest["prompt_version"]
    assert (output / "full/errors.jsonl").exists()
    assert (output / "full/audit_template.jsonl").exists()
    with pytest.raises(FileExistsError):
        run_evaluation(cases_path, labels_path, ["rules"], output, labeling_info=info)


def test_no_labels_produces_no_claim_and_heldout_requires_freeze(tmp_path):
    path = tmp_path / "cases.jsonl"
    write_jsonl(path, [make_case(0)])
    result = run_evaluation(path, None, ["rules"], tmp_path / "run")
    assert not result["rules"]["scored"] and result["rules"]["precision"] is None
    with pytest.raises(ValueError, match="frozen-commit"):
        run_evaluation(path, None, ["rules"], tmp_path / "heldout", split="heldout")
    write_jsonl(path, [make_case(20)])
    with pytest.raises(ValueError, match="Held-out cases"):
        run_evaluation(path, None, ["rules"], tmp_path / "dev")


def test_incomplete_labels_rejected_before_model_call(tmp_path):
    cases_path, labels_path = tmp_path / "cases.jsonl", tmp_path / "labels.jsonl"
    write_jsonl(cases_path, [make_case(0)])
    write_jsonl(labels_path, [])
    llm = Assessor()
    with pytest.raises(ValueError):
        run_evaluation(
            cases_path,
            labels_path,
            ["full"],
            tmp_path / "run",
            llm=llm,
            labeling_info={
                "labeler": "test",
                "labeled_at": "2026-12-06T18:00:00Z",
                "ai_assisted": False,
            },
        )
    assert llm.calls == 0


def timing_rows(assignments):
    # Deliberately fixed toy timings for testing arithmetic, never evaluation artifacts.
    return [
        {
            "trial_id": a["trial_id"],
            "reviewer": "test fixture",
            "seconds": 360 if a["condition"] == "manual" else 120,
            "completed": True,
            "includes_editing": True,
        }
        for a in assignments
    ]


def test_timing_assignment_balanced_distinct_randomized_and_reproducible():
    cases = [make_case(i) for i in range(20)]
    assignments = prepare(cases)
    assert assignments == prepare(cases)
    assert len({a["account_id"] for a in assignments}) == 20
    assert sum(a["condition"] == "manual" for a in assignments) == 10
    assert [a["trial_id"] for a in assignments] != sorted(a["trial_id"] for a in assignments)
    result = summarize(assignments, timing_rows(assignments))
    assert result["complete"]
    assert result["manual_median_minutes"] == 6
    assert result["assisted_median_minutes"] == 2
    assert result["median_paired_savings_minutes"] == 4
    assert result["median_time_reduction_percent"] == pytest.approx(200 / 3)


def test_missing_timing_withholds_medians_and_duplicates_are_rejected():
    assignments = prepare([make_case(i) for i in range(20)])
    rows = timing_rows(assignments)
    result = summarize(assignments, rows[:-1])
    assert not result["complete"] and result["manual_median_minutes"] is None
    with pytest.raises(ValueError, match="unique"):
        summarize(assignments, rows + [rows[0]])
    bad = deepcopy(rows)
    bad[0]["includes_editing"] = False
    with pytest.raises(ValueError, match="editing"):
        summarize(assignments, bad)


def test_timing_cases_are_separate_and_existing_study_is_preserved(tmp_path):
    generate_timing(tmp_path)
    cases = [json.loads(line) for line in (tmp_path / "cases.jsonl").read_text().splitlines()]
    assert len(cases) == 20
    assert all(c["case_id"].startswith("timing_") for c in cases)
    evaluation_accounts = {make_case(i)["account"]["id"] for i in range(60)}
    assert not evaluation_accounts.intersection(c["account"]["id"] for c in cases)
    assert len(prepare(cases)) == 20
    with pytest.raises(ValueError, match="already exist"):
        generate_timing(tmp_path)
