"""Score development cases offline; held-out evaluation is reserved for the frozen final run."""

import argparse
import hashlib
import json
import sys
from pathlib import Path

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
            or not item.get("reason")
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


def evaluate(cases, variant):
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
        predictions.append(
            {
                "case_id": case["case_id"],
                "predicted_positive": result["state"] == "candidate",
                "state": result["state"],
                "reason": result["reason"],
                "candidate_reasons": result["candidate_reasons"],
            }
        )
    return predictions


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cases", type=Path, default=Path("eval/cases_dev.jsonl"))
    parser.add_argument("--labels", type=Path)
    parser.add_argument("--variant", choices=["rules", "rules_gates"], default="rules")
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    if "heldout" in args.cases.name.lower() or (
        args.labels and "heldout" in args.labels.name.lower()
    ):
        parser.error(
            "This command evaluates development cases only; "
            "held-out cases require a separate frozen evaluation."
        )
    try:
        raw = args.cases.read_bytes()
        cases = [json.loads(line) for line in raw.decode("utf-8").splitlines() if line.strip()]
        if not cases:
            raise ValueError("Cases file is empty.")
        predictions = evaluate(cases, args.variant)
        metrics = {
            "scored": False,
            "reason": "human_labels_not_provided",
            "precision": None,
            "recall": None,
        }
        if args.labels:
            labels = [
                json.loads(line)
                for line in args.labels.read_text(encoding="utf-8").splitlines()
                if line.strip()
            ]
            metrics = {"scored": True, **score(predictions, labels)}
        metrics.update(
            {
                "cases": len(cases),
                "predicted_positives": sum(p["predicted_positive"] for p in predictions),
                "needs_context": sum(p["state"] == "needs_context" for p in predictions),
            }
        )
        output = args.output or Path("eval/results/dev") / args.variant
        output.mkdir(parents=True, exist_ok=True)
        (output / "predictions.jsonl").write_text(
            "".join(json.dumps(p) + "\n" for p in predictions), encoding="utf-8"
        )
        (output / "metrics.json").write_text(json.dumps(metrics, indent=2) + "\n", encoding="utf-8")
        _, policy = load_config()
        (output / "run.json").write_text(
            json.dumps(
                {
                    "variant": args.variant,
                    "rule_version": policy["rule_version"],
                    "cases_sha256": hashlib.sha256(raw).hexdigest(),
                    "labels_sha256": hashlib.sha256(args.labels.read_bytes()).hexdigest()
                    if args.labels
                    else None,
                    "model": None,
                    "prompt_version": None,
                },
                indent=2,
            )
            + "\n",
            encoding="utf-8",
        )
        print(json.dumps(metrics, indent=2))
    except (OSError, ValueError, KeyError) as exc:
        print(f"Development evaluation failed: {exc}", file=sys.stderr)
        raise SystemExit(1) from None


if __name__ == "__main__":
    main()
