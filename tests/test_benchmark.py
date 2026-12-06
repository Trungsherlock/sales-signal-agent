import json

import pytest

from scripts.benchmark import summarize_run
from scripts.evaluate import write_jsonl
from tests.test_generation import assessment


def make_run(folder, records):
    (folder / "full").mkdir()
    (folder / "run.json").write_text(json.dumps({"status": "complete", "model": "fixture"}))
    write_jsonl(folder / "full/assessments.jsonl", records)
    write_jsonl(folder / "full/predictions.jsonl", [{"case_id": key} for key in ("a", "b", "c")])


def test_benchmark_separates_gate_skips_failure_rates_and_recorded_latency(tmp_path):
    make_run(
        tmp_path,
        [
            {
                "case_id": "a",
                "inputs": {"candidate_reasons": [{"evidence_ids": ["event1"]}]},
                "output": {
                    "raw": json.dumps(assessment()),
                    "latency_ms": 2500,
                    "attempts": [{"http_status": 503}, {"http_status": 200}],
                },
            },
            {
                "case_id": "b",
                "error": "Connection failed",
                "generation_status": "failed",
                "error_details": {"attempts": [{"error": "transport"}, {"error": "transport"}]},
            },
        ],
    )
    report = summarize_run(tmp_path)
    assert report["accounts"] == 3 and report["model_assessments"] == 2
    assert report["gate_skipped_accounts"] == 1
    assert report["valid_output_rate"] == 0.5 and report["provider_attempts"] == 4
    assert report["median_api_seconds"] == report["p95_api_seconds"] == 2.5
    assert report["latency_samples"] == 1 and report["failed_assessments"] == 1
    assert report["human_time_savings"] is None


def test_failed_run_does_not_invent_latency_or_drop_failures(tmp_path):
    make_run(tmp_path, [{"case_id": "a", "error": "Failed", "generation_status": "failed"}])
    report = summarize_run(tmp_path)
    assert report["valid_output_rate"] == 0
    assert report["median_api_seconds"] is None and report["latency_samples"] == 0


def test_incomplete_run_is_rejected(tmp_path):
    (tmp_path / "run.json").write_text('{"status":"interrupted"}')
    with pytest.raises(ValueError, match="completed"):
        summarize_run(tmp_path)
