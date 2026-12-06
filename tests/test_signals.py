from copy import deepcopy
from datetime import timedelta

import httpx
import pytest
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.integrations.hubspot import HubSpotClient
from app.models import Recommendation, SignalRun
from app.services.facts import build_facts, iso, utc
from app.services.gates import evaluate_account
from app.services.signals import load_config
from app.worker import run_once
from scripts.demo_data import AS_OF
from scripts.evaluate import evaluate, score
from scripts.generate_dataset import make_case
from scripts.seed_demo import seed_accounts


def evaluate_case(case, history=None):
    catalog, policy = load_config()
    return evaluate_account(
        case["account"],
        case["events"],
        case["crm_snapshot"],
        utc(case["as_of"]),
        catalog,
        policy,
        history,
    )


def test_window_boundaries_and_collapse_with_distinct_users():
    case = make_case(0)
    _, policy = load_config()
    event = case["events"][0]
    events = []
    for index, minutes in enumerate([7 * 24 * 60, 180, 121, 60, 0]):
        events.append(
            {
                **deepcopy(event),
                "event_id": str(index),
                "occurred_at": iso(AS_OF - timedelta(minutes=minutes)),
            }
        )
    facts = build_facts(case["account"], events, AS_OF, policy)
    assert facts["window_event_ids"] == ["0", "1", "2", "3"]
    assert [item["event_ids"] for item in facts["friction_occasions"]] == [["0"], ["1", "2"], ["3"]]
    events.append({**events[2], "event_id": "other_user", "user_id": "other"})
    assert len(build_facts(case["account"], events, AS_OF, policy)["friction_occasions"]) == 4


def test_membership_deduplicates_joins_and_keeps_pending_distinct():
    case = make_case(1)
    _, policy = load_config()
    invitation = next(e for e in case["events"] if e["event_type"] == "teammate_invited")
    join = {
        **invitation,
        "event_id": "join",
        "event_type": "teammate_joined",
        "occurred_at": iso(AS_OF - timedelta(hours=1)),
    }
    events = case["events"] + [join, {**join, "event_id": "repeated_join"}]
    facts = build_facts(case["account"], events, AS_OF, policy)
    assert facts["accepted_members"] == 4
    assert invitation["properties"]["invite_id"] not in facts["pending_invite_ids"]
    earlier = build_facts(case["account"], events, AS_OF - timedelta(hours=2), policy)
    assert earlier["accepted_members"] == 3
    assert invitation["properties"]["invite_id"] in earlier["pending_invite_ids"]
    unknown = {**join, "event_id": "unknown", "properties": {"invite_id": "unseen"}}
    assert build_facts(case["account"], [unknown], AS_OF, policy)["warnings"]


def test_seat_limit_requires_exceeding_it():
    case = make_case(1)
    case["account"]["baseline_accepted_members"] = 0
    case["events"] = [e for e in case["events"] if e["event_type"] == "teammate_invited"][:3]
    assert evaluate_case(case)["reason"] == "no_fresh_signal"


@pytest.mark.parametrize(
    "index,state,reason",
    [
        (0, "candidate", "eligible_for_assessment"),
        (1, "candidate", "eligible_for_assessment"),
        (3, "suppressed", "existing_open_task"),
        (4, "suppressed", "recent_outreach"),
        (5, "needs_context", "missing_context"),
        (6, "suppressed", "no_relevant_upgrade"),
        (7, "suppressed", "no_fresh_signal"),
        (8, "suppressed", "no_fresh_signal"),
    ],
)
def test_frozen_cases_share_demo_gate_logic(index, state, reason):
    result = evaluate_case(make_case(index))
    assert (result["state"], result["reason"]) == (state, reason)


def test_active_deal_and_missing_crm_are_conservative():
    case = make_case(0)
    case["crm_snapshot"]["deals"] = [{"id": "deal", "properties": {"hs_is_closed": "false"}}]
    assert evaluate_case(case)["reason"] == "active_deal"
    case["crm_snapshot"]["deals"][0]["properties"]["hs_is_closed"] = "true"
    assert evaluate_case(case)["state"] == "candidate"
    case["crm_snapshot"] = {"error": "unavailable"}
    assert evaluate_case(case)["state"] == "needs_context"


def test_review_cooldown_and_old_evidence_cannot_reappear():
    case = make_case(0)
    history = [{"review_state": "rejected", "reviewed_at": iso(AS_OF - timedelta(days=1))}]
    assert evaluate_case(case, history)["reason"] == "review_cooldown"
    case["as_of"] = iso(AS_OF + timedelta(days=8))
    assert evaluate_case(case, history)["reason"] == "no_fresh_signal"
    history = [{"review_state": "awaiting_review", "hubspot_task_id": "known-task"}]
    assert evaluate_case(case, history)["reason"] == "awaiting_review"


def test_fresh_evidence_after_cooldown_preserves_membership_baseline():
    case = make_case(1)
    history = [{"review_state": "rejected", "reviewed_at": iso(AS_OF - timedelta(days=8))}]
    assert evaluate_case(case, history)["state"] == "candidate"


def test_metrics_count_rule_misses_and_refuse_incomplete_labels():
    predictions = [
        {"case_id": "a", "predicted_positive": True},
        {"case_id": "b", "predicted_positive": False},
    ]
    labels = [
        {"case_id": name, "label": "actionable", "needs_context": False, "reason": "human review"}
        for name in ("a", "b")
    ]
    metrics = score(predictions, labels)
    assert (metrics["tp"], metrics["fn"], metrics["precision"], metrics["recall"]) == (1, 1, 1, 0.5)
    with pytest.raises(ValueError, match="all case IDs"):
        score(predictions, labels[:1])
    metrics = score([{**p, "predicted_positive": False} for p in predictions], labels)
    assert metrics["precision"] is None and metrics["recall"] == 0
    assert evaluate([make_case(3)], "rules")[0]["predicted_positive"]
    assert not evaluate([make_case(3)], "rules_gates")[0]["predicted_positive"]


def test_crm_reads_contact_tasks_and_known_task_ids_without_search():
    seen = []

    def handle(request):
        assert request.method == "GET"
        seen.append(request.url.path)
        if "/associations/" in request.url.path:
            links = (
                [{"toObjectId": "contact_task"}]
                if "/contacts/contact/associations/tasks" in request.url.path
                else []
            )
            return httpx.Response(200, json={"results": links})
        kind, record_id = request.url.path.split("/")[-2:]
        if "/owners/" in request.url.path:
            return httpx.Response(200, json={"id": "owner", "userId": 1, "archived": False})
        properties = {"notes_last_contacted": None, "email": "demo@example.com"}
        if kind == "tasks":
            properties = {"hs_task_status": "NOT_STARTED"}
        return httpx.Response(200, json={"id": record_id, "properties": properties})

    account = {
        "hubspot_company_id": "company",
        "hubspot_contact_id": "contact",
        "hubspot_owner_id": "owner",
    }
    with HubSpotClient("test", "2026-09", transport=httpx.MockTransport(handle)) as client:
        snapshot = client.fetch_context(account, iso(AS_OF), ["known_task"])
    assert {task["id"] for task in snapshot["tasks"]} == {"contact_task", "known_task"}
    assert not any("search" in path for path in seen)


def test_crm_failure_is_not_empty_context():
    account = {
        "hubspot_company_id": "company",
        "hubspot_contact_id": "contact",
        "hubspot_owner_id": "owner",
    }
    with HubSpotClient(
        "test", "2026-09", transport=httpx.MockTransport(lambda request: httpx.Response(503))
    ) as client:
        assert client.fetch_context(account, iso(AS_OF))["error"] == "crm_unavailable"


def test_worker_saves_decisions_without_creating_recommendations(db_connection):
    mappings = {
        account_id: {
            "hubspot_company_id": f"c{index}",
            "hubspot_contact_id": f"p{index}",
            "hubspot_owner_id": "owner_demo",
        }
        for index, account_id in enumerate(("acct_northstar", "acct_northstar_existing_task"))
    }
    seed_accounts(db_connection, mappings)
    from app.models import Event
    from scripts.demo_data import demo_events

    for event in demo_events():
        db_connection.execute(Event.__table__.insert().values(**event, payload_hash="a" * 64))

    class Client:
        def fetch_context(self, account, fetched_at, task_ids):
            snapshot = make_case(0)["crm_snapshot"]
            for key in ("company", "contact", "owner"):
                snapshot[key]["id"] = account[f"hubspot_{key}_id"]
            snapshot["fetched_at"] = fetched_at
            if account["id"] == "acct_northstar_existing_task":
                snapshot["tasks"] = [
                    {"id": "existing", "properties": {"hs_task_status": "NOT_STARTED"}}
                ]
            return snapshot

    results = run_once(db_connection, AS_OF, Client())
    assert [result["state"] for result in results] == ["candidate", "suppressed"]
    with Session(db_connection) as session:
        assert session.scalar(select(func.count()).select_from(SignalRun)) == 2
        assert session.scalar(select(func.count()).select_from(Recommendation)) == 0
