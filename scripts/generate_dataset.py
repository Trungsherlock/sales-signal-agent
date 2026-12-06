"""Generate small, reproducible, unlabeled synthetic account snapshots (no API calls)."""

import argparse
import json
import random
from datetime import timedelta
from pathlib import Path

from scripts.demo_data import AS_OF, BASELINE_AT, DEMO_IDENTITY, iso

SEED = 20261206


def make_case(index: int) -> dict:
    rng = random.Random(SEED + index)
    split = "dev" if index < 20 else "heldout"
    case_id = f"{split}_{index + 1:03d}"
    account_id = f"eval_{case_id}"
    company_id, contact_id = f"company_{case_id}", f"contact_{case_id}"
    kind = index % 12
    account = {
        "id": account_id,
        "name": f"Fictional Studio {rng.randrange(1000, 9999)}",
        "plan": "team" if kind == 6 else "free",
        "baseline_accepted_members": 3,
        "baseline_pending_invite_ids": [],
        "baseline_at": iso(BASELINE_AT),
        "hubspot_company_id": company_id,
        "hubspot_contact_id": contact_id,
        "hubspot_owner_id": "owner_demo",
    }
    crm = {
        "fetched_at": iso(AS_OF),
        "company": {"id": company_id, "properties": {"name": account["name"]}},
        "contact": {
            "id": contact_id,
            "properties": {"firstname": "Alex", "email": f"alex-{case_id}@example.com"},
        },
        "owner": {"id": "owner_demo", "userId": 1, "archived": False},
        "tasks": [],
        "deals": [],
        "outreach": [],
        "notes": [],
    }
    events = []

    def add(event_type, properties, hours_ago, user=1):
        events.append(
            {
                "event_id": f"{account_id}_evt_{len(events):02d}",
                "account_id": account_id,
                "user_id": f"{account_id}_user_{user}",
                "event_type": event_type,
                "occurred_at": iso(AS_OF - timedelta(hours=hours_ago)),
                "properties": properties,
            }
        )

    if kind not in (1, 11):
        count = rng.choice([2, 3, 4])
        for n in range(count):
            hours = (
                1 + n / 12
                if kind == 7
                else 200 + n * 3
                if kind == 8
                else 36 + n * 12 + rng.randrange(3)
            )
            add(
                "plan_limit_hit",
                {"feature": "exports", "limit": 10, "period": "calendar_month"},
                hours,
            )
    if kind in (1, 2):
        for n in range(rng.choice([3, 4])):
            invite = f"{account_id}_invite_{n}"
            add("teammate_invited", {"invite_id": invite}, 70 + n)
            if n == 0 and index % 2 == 0:
                add("teammate_joined", {"invite_id": invite}, 48)
    if kind == 3:
        crm["tasks"].append(
            {
                "id": f"task_{case_id}",
                "properties": {
                    "hs_task_subject": "Review account expansion",
                    "hs_task_status": "NOT_STARTED",
                    "hubspot_owner_id": "owner_demo",
                },
            }
        )
    if kind == 4:
        crm["outreach"].append(
            {
                "id": f"outreach_{case_id}",
                "occurred_at": iso(AS_OF - timedelta(days=2)),
                "type": "sales_email",
            }
        )
    if kind == 5:
        account["hubspot_contact_id"] = None
        crm["contact"] = None
    if kind == 9:
        crm["notes"].append(
            {
                "id": f"note_{case_id}",
                "body": (
                    "Customer says this week's export spike is a one-time archive migration. "
                    "Normal work resumes next week; they asked us to check back afterward."
                ),
            }
        )
    if kind == 10:
        crm["notes"].append(
            {
                "id": f"note_{case_id}",
                "body": (
                    "Contact requested no upgrade pitches until January 2027 "
                    "while resolving a billing dispute."
                ),
            }
        )
    if kind == 11:
        account["baseline_accepted_members"] = 1
        add("teammate_invited", {"invite_id": f"{account_id}_invite_0"}, 48)
    add("feature_used", {"feature": "exports"}, 210 if kind == 8 else 24, user=2)
    return {
        "case_id": case_id,
        "source": "synthetic",
        "as_of": iso(AS_OF),
        "account": account,
        "events": sorted(events, key=lambda event: event["occurred_at"]),
        "crm_snapshot": crm,
    }


def generate(output: Path):
    output.mkdir(parents=True, exist_ok=True)
    cases = [make_case(index) for index in range(60)]
    for split, group in (("dev", cases[:20]), ("heldout", cases[20:])):
        content = "".join(
            json.dumps(case, sort_keys=True, ensure_ascii=True) + "\n" for case in group
        )
        (output / f"cases_{split}.jsonl").write_bytes(content.encode("utf-8"))
    metadata = {
        "dataset_version": DEMO_IDENTITY["dataset_version"],
        "seed": SEED,
        "as_of": iso(AS_OF),
        "development_cases": 20,
        "heldout_cases": 40,
        "labels_generated": False,
        "limitations": "Synthetic cases share scenario families; not real sales evidence.",
    }
    (output / "dataset.json").write_text(json.dumps(metadata, indent=2) + "\n", encoding="utf-8")
    return metadata


def generate_timing(output: Path):
    """Use separate account IDs so labeling the evaluation set cannot expose timing accounts."""
    output.mkdir(parents=True, exist_ok=True)
    path = output / "cases.jsonl"
    if path.exists():
        raise ValueError("Timing cases already exist; do not overwrite an active study.")
    cases = [
        json.loads(json.dumps(make_case(i)).replace("heldout_", "timing_")) for i in range(60, 80)
    ]
    path.write_text(
        "".join(json.dumps(case, sort_keys=True) + "\n" for case in cases), encoding="utf-8"
    )
    metadata = {
        "dataset_version": "timing-v1",
        "source": "synthetic",
        "seed": SEED,
        "cases": len(cases),
        "labels_generated": False,
        "limitations": "Separate IDs, shared scenario families; approximate task matching.",
    }
    (output / "dataset.json").write_text(json.dumps(metadata, indent=2) + "\n", encoding="utf-8")
    return metadata


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=Path("eval"))
    parser.add_argument(
        "--timing-only", action="store_true", help="Generate separate timing accounts only"
    )
    args = parser.parse_args()
    try:
        result = (
            generate_timing(args.output / "timing") if args.timing_only else generate(args.output)
        )
    except (OSError, ValueError) as exc:
        parser.exit(1, f"Dataset generation failed: {exc}\n")
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
