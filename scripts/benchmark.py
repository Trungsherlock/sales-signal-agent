"""Summarize recorded API latency and output validity without new provider calls."""

import argparse
import hashlib
import json
import math
from datetime import UTC, datetime
from pathlib import Path
from statistics import median

from app.integrations.llm import validate_assessment
from scripts.evaluate import read_jsonl


def summarize_run(folder):
    manifest_path = folder / "run.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    if manifest.get("status") != "complete":
        raise ValueError("Use a completed evaluation run; interrupted samples are incomplete.")
    path = folder / "full/assessments.jsonl"
    records = read_jsonl(path) if path.exists() else []
    if len({r["case_id"] for r in records}) != len(records):
        raise ValueError("Assessment case IDs must be unique.")
    latencies, valid, drafts, errors, attempts = [], 0, 0, {}, 0
    for record in records:
        output = record.get("output")
        if output:
            latency = output.get("latency_ms")
            if (
                isinstance(latency, (int, float))
                and not isinstance(latency, bool)
                and math.isfinite(latency)
                and latency >= 0
            ):
                latencies.append(latency / 1000)
            attempts += len(output.get("attempts", [])) or 1
        else:
            attempts += len(record.get("error_details", {}).get("attempts", [])) or 1
        if record.get("error"):
            error = record.get("generation_status", "failed")
        else:
            try:
                result = validate_assessment(output["raw"], record["inputs"])
                valid += 1
                drafts += result.action == "recommend_review"
                continue
            except (KeyError, TypeError, ValueError):
                error = "invalid_output"
        errors[error] = errors.get(error, 0) + 1
    ordered = sorted(latencies)
    predictions_path = folder / "full/predictions.jsonl"
    predictions = read_jsonl(predictions_path)
    if len({r["case_id"] for r in predictions}) != len(predictions):
        raise ValueError("Prediction case IDs must be unique.")
    if not {r["case_id"] for r in records} <= {r["case_id"] for r in predictions}:
        raise ValueError("Assessments must belong to evaluated accounts.")
    return {
        "source_run": str(folder),
        "source_manifest_sha256": hashlib.sha256(manifest_path.read_bytes()).hexdigest(),
        "assessments_sha256": hashlib.sha256(path.read_bytes()).hexdigest()
        if path.exists()
        else None,
        "provider": manifest.get("provider"),
        "model": manifest.get("model"),
        "prompt_version": manifest.get("prompt_version"),
        "validation_version": manifest.get("validation_version"),
        "accounts": len(predictions),
        "model_assessments": len(records),
        "gate_skipped_accounts": len(predictions) - len(records),
        "provider_attempts": attempts,
        "valid_assessments": valid,
        "valid_output_rate": valid / len(records) if records else None,
        "drafts_generated": drafts,
        "failed_assessments": len(records) - valid,
        "failure_counts": errors,
        "latency_samples": len(ordered),
        "median_api_seconds": median(ordered) if ordered else None,
        "p95_api_seconds": ordered[math.ceil(0.95 * len(ordered)) - 1] if ordered else None,
        "latency_scope": (
            "Recorded API response latency, including client retry waits; failed calls without "
            "recorded latency are excluded from latency statistics but included in failure counts."
        ),
        "human_time_savings": None,
        "limitations": (
            "Small synthetic batch; API latency excludes human review, live CRM reads, task "
            "creation and Slack delivery. Schema/evidence validity does not establish factual "
            "quality or sales accuracy."
        ),
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--run", type=Path, action="append", required=True)
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    try:
        report = {
            "benchmark_type": "automated_api_latency_and_output_validity",
            "generated_at": datetime.now(UTC).isoformat(),
            "new_provider_calls": 0,
            "runs": [summarize_run(run) for run in args.run],
        }
        output = args.output or Path("eval/benchmarks") / datetime.now(UTC).strftime(
            "%Y%m%dT%H%M%S%fZ.json"
        )
        output.parent.mkdir(parents=True, exist_ok=True)
        with output.open("x", encoding="utf-8") as stream:
            stream.write(json.dumps(report, indent=2) + "\n")
        print(json.dumps({"output": str(output), **report}, indent=2))
    except (OSError, ValueError, KeyError, TypeError) as exc:
        parser.exit(1, f"Benchmark failed: {exc}\n")


if __name__ == "__main__":
    main()
