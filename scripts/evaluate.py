"""Compare frozen account snapshots; only the full variant calls the configured LLM."""

import argparse
import hashlib
import json
import sys
from contextlib import ExitStack
from datetime import UTC, datetime
from pathlib import Path

from app.config import get_settings
from app.integrations.llm import (
    PROMPT_VERSION,
    SYSTEM_PROMPT,
    VALIDATION_VERSION,
    GenerationError,
    LLMClient,
    validate_assessment,
)
from app.services.assessment import assessment_inputs
from app.services.facts import build_facts, utc
from app.services.gates import evaluate_account
from app.services.signals import evaluate_rules, load_config


def score(predictions, labels):
    ids = [item["case_id"] for item in predictions]
    if len(set(ids)) != len(ids):
        raise ValueError("Case IDs must be unique.")
    by_id = {}
    for item in labels:
        if (
            item.get("case_id") in by_id
            or item.get("label") not in ("actionable", "not_actionable")
            or not isinstance(item.get("needs_context"), bool)
            or not isinstance(item.get("reason"), str)
            or not item["reason"].strip()
            or (item["needs_context"] and item["label"] == "actionable")
        ):
            raise ValueError("Labels must be complete, unique, and manually reviewed.")
        by_id[item["case_id"]] = item
    if set(ids) != set(by_id):
        raise ValueError("Labels must match all case IDs exactly; do not score a selected subset.")
    counts = {"tp": 0, "fp": 0, "fn": 0, "tn": 0}
    for item in predictions:
        positive = by_id[item["case_id"]]["label"] == "actionable"
        counts[
            ("tp" if positive else "fp")
            if item["predicted_positive"]
            else ("fn" if positive else "tn")
        ] += 1
    predicted = counts["tp"] + counts["fp"]
    actual = counts["tp"] + counts["fn"]
    return {
        **counts,
        "precision": counts["tp"] / predicted if predicted else None,
        "recall": counts["tp"] / actual if actual else None,
        "precision_undefined_reason": None if predicted else "no_predicted_positives",
        "recall_undefined_reason": None if actual else "no_labeled_positives",
    }


def evaluate(cases, variant, llm=None, audit=None):
    if variant not in ("rules", "rules_gates", "full"):
        raise ValueError("Unknown evaluation variant.")
    if variant == "full" and llm is None:
        raise ValueError("Full evaluation requires the configured LLM.")
    catalog, policy = load_config()
    predictions = []
    for case in cases:
        as_of = utc(case["as_of"])
        if variant == "rules":
            facts = build_facts(case["account"], case["events"], as_of, policy)
            reasons = evaluate_rules(case["account"], facts, catalog, policy)
            result = {
                "state": "candidate" if reasons else "suppressed",
                "reason": "usage_rules_only",
                "candidate_reasons": reasons,
            }
        else:
            result = evaluate_account(
                case["account"],
                case["events"],
                case["crm_snapshot"],
                as_of,
                catalog,
                policy,
                case.get("history", []),
            )
        if variant == "full" and result["state"] == "candidate":
            inputs = assessment_inputs(
                case["account"], case["events"], result, catalog, case["crm_snapshot"]
            )
            record = {"case_id": case["case_id"], "inputs": inputs}
            try:
                output = llm.assess(inputs)
                record["output"] = output
                assessment = validate_assessment(output["raw"], inputs)
                record["assessment"] = assessment.model_dump()
                result.update(state=assessment.action, reason=assessment.reason)
            except GenerationError as exc:
                record.update(
                    error=str(exc), generation_status=exc.status, error_details=exc.details
                )
                result.update(state="withheld", reason=str(exc))
            except (ValueError, TypeError, KeyError):
                record.update(
                    error="Invalid assessment or evidence IDs.", generation_status="failed"
                )
                result.update(state="withheld", reason=record["error"])
            if audit:
                audit(record)
        predictions.append(
            {
                "case_id": case["case_id"],
                "predicted_positive": result["state"] in ("candidate", "recommend_review"),
                "state": result["state"],
                "reason": result["reason"],
                "candidate_reasons": result["candidate_reasons"],
            }
        )
    return predictions


def read_jsonl(path):
    return [
        json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()
    ]


def write_json(path, value):
    path.write_text(json.dumps(value, indent=2) + "\n", encoding="utf-8")


def write_jsonl(path, rows):
    path.write_text("".join(json.dumps(row) + "\n" for row in rows), encoding="utf-8")


def run_evaluation(
    cases_path,
    labels_path,
    variants,
    output,
    *,
    split="dev",
    llm=None,
    labeling_info=None,
    frozen_commit=None,
):
    cases = read_jsonl(cases_path)
    if not cases or len({c["case_id"] for c in cases}) != len(cases):
        raise ValueError("Cases must be nonempty with unique IDs.")
    if split not in ("dev", "heldout"):
        raise ValueError("Unknown dataset split.")
    if split == "dev" and any(c["case_id"].startswith("heldout_") for c in cases):
        raise ValueError("Held-out cases require --split heldout.")
    if split == "heldout" and (not labels_path or not frozen_commit):
        raise ValueError("Held-out evaluation requires human labels and --frozen-commit.")
    labels = read_jsonl(labels_path) if labels_path else None
    if labels is not None:
        if not labeling_info or not all(labeling_info.get(k) for k in ("labeler", "labeled_at")):
            raise ValueError("Labeling info requires labeler and labeled_at.")
        if not isinstance(labeling_info.get("ai_assisted"), bool):
            raise ValueError("Labeling info must explicitly record ai_assisted as true or false.")
        utc(labeling_info["labeled_at"])
        # Validate the entire label set before spending tokens or revealing predictions.
        score([{"case_id": c["case_id"], "predicted_positive": False} for c in cases], labels)
    if "full" in variants and llm is None:
        raise ValueError("Full evaluation requires LLM configuration.")
    if (
        not variants
        or len(set(variants)) != len(variants)
        or not set(variants) <= {"rules", "rules_gates", "full"}
    ):
        raise ValueError("Choose unique evaluation variants.")
    output.mkdir(parents=True, exist_ok=False)
    catalog, policy = load_config()
    metadata_path = cases_path.parent / "dataset.json"
    metadata = (
        json.loads(metadata_path.read_text(encoding="utf-8")) if metadata_path.exists() else {}
    )
    manifest = {
        "started_at": datetime.now(UTC).isoformat(),
        "status": "running",
        "split": split,
        "variants": variants,
        "dataset_version": metadata.get("dataset_version", "unspecified"),
        "cases_sha256": hashlib.sha256(cases_path.read_bytes()).hexdigest(),
        "labels_sha256": hashlib.sha256(labels_path.read_bytes()).hexdigest()
        if labels_path
        else None,
        "labeling_info": labeling_info,
        "frozen_commit": frozen_commit,
        "freeze_verification": "user_attested; inspect the recorded Git commit independently",
        "rule_version": policy["rule_version"],
        "policy": policy,
        "catalog": catalog,
        "provider": llm.provider if llm else None,
        "model": llm.model if llm else None,
        "effort": getattr(llm, "effort", None),
        "max_retries": getattr(llm, "max_retries", 0),
        "prompt_version": PROMPT_VERSION if llm else None,
        "validation_version": VALIDATION_VERSION if llm else None,
        "system_prompt": SYSTEM_PROMPT if llm else None,
        "limitations": (
            "Synthetic scenario families; author labeling/timing may limit generalization."
        ),
    }
    write_json(output / "run.json", manifest)
    summaries = {}
    try:
        for variant in variants:
            folder = output / variant
            folder.mkdir()

            def audit(record):
                with (folder / "assessments.jsonl").open("a", encoding="utf-8") as stream:
                    stream.write(json.dumps(record) + "\n")

            predictions = evaluate(cases, variant, llm, audit)
            metrics = {
                "scored": False,
                "reason": "human_labels_not_provided",
                "precision": None,
                "recall": None,
            }
            if labels is not None:
                metrics = {"scored": True, **score(predictions, labels)}
            metrics.update(
                cases=len(cases),
                predicted_positives=sum(p["predicted_positive"] for p in predictions),
                needs_context=sum(p["state"] == "needs_context" for p in predictions),
                withheld=sum(p["state"] == "withheld" for p in predictions),
            )
            write_jsonl(folder / "predictions.jsonl", predictions)
            write_json(folder / "metrics.json", metrics)
            summaries[variant] = metrics
            if labels is not None:
                by_id = {label["case_id"]: label for label in labels}
                write_jsonl(
                    folder / "errors.jsonl",
                    [
                        {**p, "human_label": by_id[p["case_id"]]}
                        for p in predictions
                        if p["predicted_positive"] != (by_id[p["case_id"]]["label"] == "actionable")
                        or p["state"] == "withheld"
                    ],
                )
            if variant == "full":
                records = (
                    read_jsonl(folder / "assessments.jsonl")
                    if (folder / "assessments.jsonl").exists()
                    else []
                )
                write_jsonl(
                    folder / "audit_template.jsonl",
                    [
                        {
                            "case_id": r["case_id"],
                            "reviewer": None,
                            "supported": None,
                            "notes": None,
                        }
                        for r in records
                        if r.get("assessment", {}).get("action") == "recommend_review"
                    ],
                )
        manifest.update(status="complete", completed_at=datetime.now(UTC).isoformat())
    except Exception:
        manifest["status"] = "interrupted"
        write_json(output / "run.json", manifest)
        raise
    write_json(output / "run.json", manifest)
    write_json(output / "comparison.json", summaries)
    return summaries


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--split", choices=["dev", "heldout"], default="dev")
    parser.add_argument("--cases", type=Path)
    parser.add_argument("--labels", type=Path)
    parser.add_argument("--labeling-info", type=Path)
    parser.add_argument("--frozen-commit", help="Git commit containing the frozen held-out labels")
    parser.add_argument(
        "--variant", choices=["rules", "rules_gates", "full", "all"], default="rules"
    )
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    try:
        cases = args.cases or Path(f"eval/cases_{args.split}.jsonl")
        if args.split == "dev" and (
            "heldout" in cases.name.lower()
            or (args.labels and "heldout" in args.labels.name.lower())
        ):
            raise ValueError("Held-out files require --split heldout.")
        info = (
            json.loads(args.labeling_info.read_text(encoding="utf-8"))
            if args.labeling_info
            else None
        )
        variants = ["rules", "rules_gates", "full"] if args.variant == "all" else [args.variant]
        output = args.output or Path("eval/results") / args.split / datetime.now(UTC).strftime(
            "%Y%m%dT%H%M%S%fZ"
        )
        with ExitStack() as stack:
            llm = None
            if "full" in variants:
                settings = get_settings()
                llm = stack.enter_context(
                    LLMClient(
                        settings.llm_api_key.get_secret_value(),
                        settings.llm_model,
                        provider=settings.llm_provider,
                        effort=settings.llm_effort,
                        max_retries=1,
                    )
                )
            metrics = run_evaluation(
                cases,
                args.labels,
                variants,
                output,
                split=args.split,
                llm=llm,
                labeling_info=info,
                frozen_commit=args.frozen_commit,
            )
        print(json.dumps({"output": str(output), "comparison": metrics}, indent=2))
    except (OSError, ValueError, KeyError, TypeError) as exc:
        print(f"Evaluation failed: {exc}", file=sys.stderr)
        raise SystemExit(1) from None


if __name__ == "__main__":
    main()
