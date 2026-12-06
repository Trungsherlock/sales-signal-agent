import json
from datetime import timedelta
from pathlib import Path

import yaml

from app.services.facts import utc

ROOT = Path(__file__).resolve().parents[2]


def load_config():
    catalog = json.loads((ROOT / "config/product_catalog.json").read_text(encoding="utf-8"))
    policy = yaml.safe_load((ROOT / "config/signals.yaml").read_text(encoding="utf-8"))
    return catalog, policy


def history_policy(history: list[dict], as_of, policy):
    if any(
        item.get("generation_status") in ("pending", "failed", "refused", "truncated")
        for item in history
    ):
        return "generation_needs_inspection", None
    if any(item.get("review_state") == "awaiting_review" for item in history):
        return "awaiting_review", None
    reviews = [utc(item["reviewed_at"]) for item in history if item.get("reviewed_at")]
    last_review = max(reviews, default=None)
    if last_review and utc(as_of) - last_review < timedelta(days=policy["cooldown_days"]):
        return "review_cooldown", last_review
    return None, last_review


def evaluate_rules(account: dict, facts: dict, catalog: dict, policy: dict) -> list[dict]:
    reasons = []
    occasions = facts["friction_occasions"]
    if len(occasions) >= policy["plan_friction"]["min_occasions"]:
        reasons.append(
            {
                "signal": "plan_friction",
                "evidence_ids": [
                    event_id for occasion in occasions for event_id in occasion["event_ids"]
                ],
            }
        )
    plan = catalog["plans"].get(account["plan"])
    invitations = facts["recent_invitation_evidence"]
    if (
        plan
        and len(invitations) >= policy["team_expansion"]["min_distinct_invites"]
        and (
            not policy["team_expansion"]["require_over_seat_limit"]
            or facts["accepted_members"] + len(facts["pending_invite_ids"])
            > plan["accepted_member_limit"]
        )
    ):
        reasons.append(
            {
                "signal": "team_expansion",
                "evidence_ids": [event_id for ids in invitations.values() for event_id in ids],
            }
        )
    return reasons
