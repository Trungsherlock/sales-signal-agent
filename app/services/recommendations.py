"""Persist an assessment before attempting a single associated CRM task create."""

import json
from datetime import UTC, datetime, timedelta
from html import escape
from uuid import UUID

from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from app.integrations.hubspot import HubSpotError
from app.integrations.llm import (
    PROMPT_VERSION,
    SYSTEM_PROMPT,
    GenerationError,
    validate_assessment,
)
from app.models import Account, Recommendation, SignalRun


def task_body(rec):
    lines = [
        rec.marker,
        "Awaiting human review. Outreach draft only; no email has been sent.",
        f"Reason: {rec.reason}",
        f"Brief: {rec.why_now}",
        f"Evidence: {', '.join(rec.evidence_ids)}",
        f"Subject: {rec.subject}",
        rec.email_draft,
    ]
    return "<br>".join(escape(line).replace("\n", "<br>") for line in lines)


def generate_recommendation(engine, result, account, events, catalog, llm, hubspot):
    """Reserve under an account lock. An interrupted/failed reservation needs inspection."""
    with Session(engine) as session, session.begin():
        session.scalar(select(Account).where(Account.id == account["id"]).with_for_update())
        existing = session.scalar(
            select(Recommendation).where(
                Recommendation.account_id == account["id"],
                or_(
                    Recommendation.review_state == "awaiting_review",
                    Recommendation.generation_status.in_(
                        ("pending", "failed", "refused", "truncated")
                    ),
                ),
            )
        )
        if existing:
            return {
                "state": "suppressed",
                "reason": "awaiting_review"
                if existing.review_state
                else "generation_needs_inspection",
                "recommendation_id": str(existing.id),
                "existing_task_id": existing.hubspot_task_id,
            }
        run = session.get(SignalRun, UUID(result["signal_run_id"]))
        inputs = json.loads(
            json.dumps(
                {
                    "account": account,
                    "facts": result["facts"],
                    "candidate_reasons": result["candidate_reasons"],
                    "events": [
                        {
                            key: event[key]
                            for key in (
                                "event_id",
                                "user_id",
                                "event_type",
                                "occurred_at",
                                "properties",
                            )
                        }
                        for event in events
                        if event["event_id"] in result["facts"]["window_event_ids"]
                    ],
                    "catalog": catalog,
                    "crm_snapshot": run.crm_snapshot,
                },
                default=lambda value: value.isoformat(),
            )
        )
        run.facts = {
            **run.facts,
            "generation": {
                "provider": llm.provider,
                "prompt_version": PROMPT_VERSION,
                "system_prompt": SYSTEM_PROMPT,
                "model": llm.model,
                "inputs": inputs,
            },
        }
        # Reserve the account before any external request. A crash must not duplicate a task.
        rec = Recommendation(
            signal_run_id=run.id,
            account_id=account["id"],
            model=llm.model,
            prompt_version=PROMPT_VERSION,
        )
        session.add(rec)
        session.flush()
        rec_id = rec.id

    try:
        output = llm.assess(inputs)
    except GenerationError as exc:
        with Session(engine) as session, session.begin():
            rec = session.get(Recommendation, rec_id)
            rec.generation_status = exc.status
            rec.generation_error = str(exc)
        return {"state": "withheld", "reason": str(exc), "recommendation_id": str(rec_id)}

    with Session(engine) as session, session.begin():
        rec = session.get(Recommendation, rec_id)
        run = session.get(SignalRun, rec.signal_run_id)
        run.facts = {**run.facts, "generation": {**run.facts["generation"], "output": output}}
        for key in ("model", "latency_ms", "input_tokens", "output_tokens"):
            setattr(rec, key, output.get(key))
        try:
            assessment = validate_assessment(output["raw"], inputs)
        except (ValueError, TypeError, KeyError):
            rec.generation_status = "failed"
            rec.generation_error = "Invalid assessment; inspect saved output before retrying."
            return {
                "state": "withheld",
                "reason": rec.generation_error,
                "recommendation_id": str(rec_id),
            }
        rec.generation_status = "succeeded"
        rec.assessment_state = assessment.action
        for key in (
            "opportunity_type",
            "reason",
            "why_now",
            "subject",
            "email_draft",
            "evidence_ids",
            "missing_context",
        ):
            setattr(rec, key, getattr(assessment, key))
        if assessment.action != "recommend_review":
            rec.review_state = None
            return {
                "state": assessment.action,
                "reason": assessment.reason,
                "recommendation_id": str(rec_id),
            }
        rec.review_state = "awaiting_review"

    # Resolve association types before marking the create as pending.
    try:
        associations = [
            {
                "to": {"id": account[f"hubspot_{kind}_id"]},
                "types": [hubspot.association_type("tasks", target)],
            }
            for kind, target in (("company", "companies"), ("contact", "contacts"))
        ]
        with Session(engine) as session, session.begin():
            rec = session.get(Recommendation, rec_id)
            properties = {
                "hs_task_subject": f"[SSA Review] {account['name']}",
                "hs_task_body": task_body(rec),
                "hs_timestamp": (datetime.now(UTC) + timedelta(days=1)).isoformat(),
                "hubspot_owner_id": account["hubspot_owner_id"],
                "hs_task_status": "NOT_STARTED",
                "hs_task_type": "TODO",
            }
            rec.generation_error = (
                "Task create pending or uncertain. Inspect HubSpot by recommendation marker; "
                "do not retry automatically."
            )
        created = hubspot.create("tasks", properties, associations)
        if not created.get("id"):
            raise HubSpotError("Task response has no ID; inspect HubSpot before retrying.")
        with Session(engine) as session, session.begin():
            rec = session.get(Recommendation, rec_id)
            rec.hubspot_task_id = str(created["id"])
            rec.generation_error = None
        return {
            "state": "recommend_review",
            "reason": assessment.reason,
            "recommendation_id": str(rec_id),
            "existing_task_id": str(created["id"]),
        }
    except HubSpotError as exc:
        with Session(engine) as session, session.begin():
            rec = session.get(Recommendation, rec_id)
            rec.generation_error = str(exc)
        return {
            "state": "withheld",
            "reason": str(exc),
            "recommendation_id": str(rec_id),
        }
