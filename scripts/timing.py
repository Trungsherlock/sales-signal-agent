"""Assign distinct matched accounts, record real preparation time, and summarize medians."""

import argparse
import json
import random
from datetime import UTC, datetime
from pathlib import Path
from statistics import median
from time import perf_counter

from scripts.evaluate import read_jsonl, write_jsonl


def prepare(cases, pairs=10, seed=20261206):
    if pairs < 10 or len(cases) < pairs * 2:
        raise ValueError("Use at least 10 pairs (20 distinct account tasks).")
    if len({c["case_id"] for c in cases}) != len(cases) or len(
        {c["account"]["id"] for c in cases}
    ) != len(cases):
        raise ValueError("Timing cases and accounts must be distinct to avoid repeat exposure.")

    # Roughly match observable workload without using labels or detector predictions.
    def workload(case):
        crm = case["crm_snapshot"]
        return (
            case["account"]["plan"],
            case["account"]["baseline_accepted_members"],
            len(case["events"]),
            len(crm.get("tasks", [])),
            len(crm.get("notes", [])),
        )

    ordered = sorted(cases, key=workload)[: pairs * 2]
    rng = random.Random(seed)
    trials = []
    for index in range(pairs):
        conditions = ["manual", "assisted"]
        rng.shuffle(conditions)
        for case, condition in zip(ordered[index * 2 : index * 2 + 2], conditions, strict=True):
            trials.append(
                {
                    "trial_id": f"trial_{len(trials) + 1:03d}",
                    "pair_id": f"pair_{index + 1:02d}",
                    "case_id": case["case_id"],
                    "account_id": case["account"]["id"],
                    "condition": condition,
                    "seed": seed,
                }
            )
    rng.shuffle(trials)
    for order, trial in enumerate(trials, 1):
        trial["order"] = order
    return trials


def summarize(assignments, measurements):
    by_id = {trial["trial_id"]: trial for trial in assignments}
    if not assignments or len(by_id) != len(assignments):
        raise ValueError("Assignments must be nonempty and unique.")
    seen, exposures, times = set(), set(), {"manual": [], "assisted": []}
    measured = {}
    for row in measurements:
        trial_id = row.get("trial_id")
        if trial_id not in by_id or trial_id in seen:
            raise ValueError("Measurements must identify unique assigned trials.")
        if (
            not isinstance(row.get("seconds"), (int, float))
            or isinstance(row["seconds"], bool)
            or not 0 < row["seconds"] < float("inf")
            or row.get("completed") is not True
            or row.get("includes_editing") is not True
            or not row.get("reviewer")
        ):
            raise ValueError(
                "Each timing needs positive seconds, reviewer, completion, and editing included."
            )
        trial = by_id[trial_id]
        exposure = (row["reviewer"], trial["account_id"])
        if exposure in exposures:
            raise ValueError("A reviewer must not see the same account twice.")
        exposures.add(exposure)
        seen.add(trial_id)
        times[trial["condition"]].append(row["seconds"])
        measured[trial_id] = row["seconds"]
    pairs = {}
    for trial in assignments:
        pairs.setdefault(trial["pair_id"], []).append(trial)
    if any(
        sorted(t["condition"] for t in pair) != ["assisted", "manual"] for pair in pairs.values()
    ):
        raise ValueError("Each matched pair requires one manual and one assisted task.")
    missing = sorted(set(by_id) - seen)
    result = {
        "complete": not missing and len(pairs) >= 10,
        "missing_trials": missing,
        "pairs": len(pairs),
        "manual_count": len(times["manual"]),
        "assisted_count": len(times["assisted"]),
        "manual_median_minutes": None,
        "assisted_median_minutes": None,
        "median_paired_savings_minutes": None,
        "median_time_reduction_percent": None,
        "reviewers": sorted({row["reviewer"] for row in measurements}),
        "limitations": (
            "Synthetic tasks, approximate matching; disclose author-run status and prior exposure."
        ),
    }
    if result["complete"]:
        manual, assisted = median(times["manual"]), median(times["assisted"])
        savings = []
        for pair in pairs.values():
            values = {trial["condition"]: measured[trial["trial_id"]] for trial in pair}
            savings.append((values["manual"] - values["assisted"]) / 60)
        result.update(
            manual_median_minutes=manual / 60,
            assisted_median_minutes=assisted / 60,
            median_paired_savings_minutes=median(savings),
            median_time_reduction_percent=(manual - assisted) / manual * 100,
        )
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    prep = commands.add_parser("prepare")
    prep.add_argument("--cases", type=Path, default=Path("eval/timing/cases.jsonl"))
    prep.add_argument("--pairs", type=int, default=10)
    prep.add_argument("--seed", type=int, default=20261206)
    prep.add_argument("--output", type=Path, default=Path("eval/timing/assignments.jsonl"))
    for command in ("record", "summarize"):
        sub = commands.add_parser(command)
        sub.add_argument("--assignments", type=Path, default=Path("eval/timing/assignments.jsonl"))
        sub.add_argument(
            "--measurements", type=Path, default=Path("eval/timing/measurements.jsonl")
        )
        if command == "record":
            sub.add_argument("--trial", required=True)
            sub.add_argument("--reviewer", required=True)
            sub.add_argument("--notes", default="")
    args = parser.parse_args()
    try:
        if args.command == "prepare":
            if args.output.exists():
                raise ValueError(
                    "Assignments already exist; preserve the original randomized order."
                )
            trials = prepare(read_jsonl(args.cases), args.pairs, args.seed)
            args.output.parent.mkdir(parents=True, exist_ok=True)
            write_jsonl(args.output, trials)
            print(json.dumps({"assignments": str(args.output), "tasks": len(trials)}, indent=2))
            return
        assignments = read_jsonl(args.assignments)
        measurements = read_jsonl(args.measurements) if args.measurements.exists() else []
        if args.command == "record":
            trial = next((t for t in assignments if t["trial_id"] == args.trial), None)
            if not trial or any(m["trial_id"] == args.trial for m in measurements):
                raise ValueError("Trial must exist and have no measurement yet.")
            expected = next(
                (
                    t
                    for t in assignments
                    if not any(m["trial_id"] == t["trial_id"] for m in measurements)
                ),
                None,
            )
            if trial != expected:
                raise ValueError("Follow the saved randomized assignment order.")
            print(json.dumps(trial, indent=2))
            input("Prepare the source files without reading them. Press Enter to start: ")
            started_at, start = datetime.now(UTC).isoformat(), perf_counter()
            input(
                "Review and prepare final outreach (or document no outreach), including edits. "
                "Press Enter when finished: "
            )
            seconds = perf_counter() - start
            row = {
                "trial_id": args.trial,
                "reviewer": args.reviewer,
                "seconds": seconds,
                "started_at": started_at,
                "finished_at": datetime.now(UTC).isoformat(),
                "completed": True,
                "includes_editing": True,
                "notes": args.notes,
            }
            summarize(assignments, measurements + [row])
            args.measurements.parent.mkdir(parents=True, exist_ok=True)
            with args.measurements.open("a", encoding="utf-8") as stream:
                stream.write(json.dumps(row) + "\n")
            print(json.dumps(row, indent=2))
        else:
            result = summarize(assignments, measurements)
            report = args.measurements.with_name(args.measurements.stem + "_summary.json")
            report.write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")
            print(json.dumps(result, indent=2))
    except (OSError, ValueError, KeyError, TypeError, EOFError) as exc:
        parser.exit(1, f"Timing command failed: {exc}\n")


if __name__ == "__main__":
    main()
