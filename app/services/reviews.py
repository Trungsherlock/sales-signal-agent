"""Save one human decision per displayed draft; deliver it with explicit recovery."""

import asyncio
from datetime import UTC, datetime
from html import escape
from uuid import UUID

from sqlalchemy import select, text, update
from sqlalchemy.orm import Session

from app.integrations.hubspot import HubSpotClient, HubSpotError
from app.integrations.slack import SlackError
from app.models import Account, Recommendation, Review


class ReviewConflict(ValueError):
    pass


def parse_reference(value):
    try:
        rec_id, version = value.split(":")
        rec_id, version = UUID(rec_id), int(version)
        if not 0 < version < 2**31:
            raise ValueError
        return rec_id, version
    except (ValueError, TypeError, AttributeError):
        raise ValueError("Invalid review reference.") from None


def review_data(engine, rec_id, settings):
    with Session(engine, join_transaction_mode="create_savepoint") as session:
        rec = session.get(Recommendation, rec_id)
        if rec is None:
            raise ReviewConflict("Recommendation not found.")
        account = session.get(Account, rec.account_id)
        review = session.scalar(
            select(Review).where(
                Review.recommendation_id == rec.id,
                Review.draft_version == rec.draft_version,
            )
        )
        portal = settings.hubspot_portal_id
        if not portal or not portal.isdigit() or not str(account.hubspot_company_id).isdigit():
            raise ValueError("Set HUBSPOT_PORTAL_ID to the number in your HubSpot URL.")
        status = rec.review_state or "not ready"
        if review:
            status += f" by {review.reviewer_id} at {review.created_at.isoformat()}"
            status += " | HubSpot synced" if review.hubspot_synced_at else " | HubSpot sync pending"
        return {
            "id": str(rec.id),
            "draft_version": rec.draft_version,
            "account_name": account.name,
            "why_now": rec.why_now,
            "subject": review.edited_subject if review and review.edited_subject else rec.subject,
            "email_draft": review.edited_text if review and review.edited_text else rec.email_draft,
            "evidence_ids": rec.evidence_ids,
            "review_state": rec.review_state,
            "status": status,
            "generation_status": rec.generation_status,
            "hubspot_task_id": rec.hubspot_task_id,
            "hubspot_url": f"https://app.hubspot.com/contacts/{portal}/record/0-2/{account.hubspot_company_id}",
            "channel": rec.slack_channel_id,
            "ts": rec.slack_message_ts,
        }


def check_displayed(rec, version, channel=None, ts=None):
    if (
        rec is None
        or rec.draft_version != version
        or rec.review_state != "awaiting_review"
        or rec.generation_status != "succeeded"
        or not rec.hubspot_task_id
        or not rec.slack_channel_id
        or not rec.slack_message_ts
        or (channel is not None and channel != rec.slack_channel_id)
        or (ts is not None and ts != rec.slack_message_ts)
    ):
        raise ReviewConflict("This draft is unavailable, stale, or already reviewed.")


def load_displayed(engine, rec_id, version, channel, ts, settings):
    with Session(engine, join_transaction_mode="create_savepoint") as session:
        check_displayed(session.get(Recommendation, rec_id), version, channel, ts)
    return review_data(engine, rec_id, settings)


def save_decision(
    engine,
    rec_id,
    version,
    reviewer,
    action,
    *,
    channel=None,
    ts=None,
    subject=None,
    draft=None,
    reason=None,
):
    if action not in ("approve", "edit", "reject"):
        raise ValueError("Unknown review action.")
    if action == "edit" and (
        not isinstance(subject, str)
        or not subject.strip()
        or len(subject) > 200
        or not isinstance(draft, str)
        or not draft.strip()
        or len(draft) > 3000
    ):
        raise ValueError("Subject and draft are required (limits: 200 and 3000 characters).")
    if reason is not None and (not isinstance(reason, str) or len(reason) > 500):
        raise ValueError("Rejection reason must be at most 500 characters.")
    with Session(engine, join_transaction_mode="create_savepoint") as session, session.begin():
        session.execute(text("SET LOCAL lock_timeout = '500ms'"))
        session.execute(text("SET LOCAL statement_timeout = '1500ms'"))
        rec = session.get(Recommendation, rec_id)
        check_displayed(rec, version, channel, ts)
        decision = "approved"
        if action == "reject":
            decision = "rejected"
        elif action == "edit" and (subject != rec.subject or draft != rec.email_draft):
            decision = "edited_approved"
        now = datetime.now(UTC)
        accepted = session.execute(
            update(Recommendation)
            .where(
                Recommendation.id == rec_id,
                Recommendation.review_state == "awaiting_review",
                Recommendation.draft_version == version,
            )
            .values(review_state=decision, reviewed_at=now)
            .returning(Recommendation.id)
        ).scalar_one_or_none()
        if accepted is None:
            raise ReviewConflict("This draft was already reviewed.")
        review = Review(
            recommendation_id=rec_id,
            draft_version=version,
            reviewer_id=reviewer,
            reviewer_role="authorized_reviewer",
            decision=decision,
            edited_subject=(subject if action == "edit" else rec.subject)
            if action != "reject"
            else None,
            edited_text=(draft if action == "edit" else rec.email_draft)
            if action != "reject"
            else None,
            reason=reason if action == "reject" else None,
            created_at=now,
        )
        session.add(review)
        session.flush()
        return str(review.id)


async def post_recommendation(engine, rec_id, settings, slack):
    if not (
        settings.slack_channel_id
        and settings.slack_team_id
        and settings.reviewer_ids
        and settings.slack_signing_secret.get_secret_value()
        and settings.demo_mode
    ):
        raise ValueError("Configure the Slack channel, workspace, signing secret, and reviewers.")
    auth = await slack.auth_test()
    if auth.get("team_id") != settings.slack_team_id:
        raise ValueError("Slack token does not match SLACK_TEAM_ID.")
    data = review_data(engine, rec_id, settings)
    with Session(engine, join_transaction_mode="create_savepoint") as session, session.begin():
        rec = session.scalar(
            select(Recommendation)
            .where(
                Recommendation.id == rec_id,
            )
            .with_for_update()
        )
        if rec.slack_message_ts:
            return {"channel": rec.slack_channel_id, "ts": rec.slack_message_ts, "reused": True}
        if rec.slack_delivery_error:
            raise ReviewConflict(
                "Previous Slack post is unresolved; inspect the channel before retrying."
            )
        if (
            rec.review_state != "awaiting_review"
            or rec.generation_status != "succeeded"
            or not rec.hubspot_task_id
        ):
            raise ReviewConflict("Only a validated draft with a HubSpot task can be posted.")
        rec.slack_delivery_error = (
            "Slack post pending or uncertain; inspect channel before retrying."
        )
    try:
        result = await slack.post_review(settings.slack_channel_id, data)
        if not result.get("channel") or not result.get("ts"):
            raise SlackError("Slack post response has no channel/message ID; inspect channel.")
    except SlackError as exc:
        with Session(engine, join_transaction_mode="create_savepoint") as session, session.begin():
            session.get(Recommendation, rec_id).slack_delivery_error = str(exc)
        raise
    with Session(engine, join_transaction_mode="create_savepoint") as session, session.begin():
        rec = session.get(Recommendation, rec_id)
        rec.slack_channel_id, rec.slack_message_ts = result["channel"], result["ts"]
        rec.slack_delivery_error = None
    return {"channel": result["channel"], "ts": result["ts"], "reused": False}


def writeback(engine, review_id, settings, client=None):
    with Session(engine, join_transaction_mode="create_savepoint") as session:
        review = session.get(Review, review_id)
        if review is None:
            raise ValueError("Review not found.")
        if review.hubspot_synced_at:
            return
        rec = session.get(Recommendation, review.recommendation_id)
        lines = [
            rec.marker,
            f"Decision: {review.decision}",
            f"Reviewer: {review.reviewer_id}",
            f"Reviewed at: {review.created_at.isoformat()}",
            f"Brief: {rec.why_now}",
            f"Evidence: {', '.join(rec.evidence_ids)}",
        ]
        if review.decision == "rejected":
            lines += [
                "Rejected. Do not use the original outreach draft.",
                f"Reason: {review.reason or '(none)'}",
            ]
        else:
            lines += [
                f"Approved subject: {review.edited_subject}",
                f"Approved draft: {review.edited_text}",
            ]
        lines.append("No email has been sent. Task remains for manual follow-up.")
        body = "<br>".join(escape(line).replace("\n", "<br>") for line in lines)
        task_id, marker = rec.hubspot_task_id, rec.marker

    def deliver(hubspot):
        task = hubspot.get("tasks", task_id, ["hs_task_body"])
        if marker not in (task.get("properties", {}).get("hs_task_body") or ""):
            raise HubSpotError("Task marker mismatch; refusing to overwrite this HubSpot task.")
        hubspot.update_task(task_id, body)

    try:
        if client is not None:
            deliver(client)
        else:
            with HubSpotClient(
                settings.hubspot_access_token.get_secret_value(), settings.hubspot_api_version
            ) as hubspot:
                deliver(hubspot)
    except (HubSpotError, ValueError) as exc:
        with Session(engine, join_transaction_mode="create_savepoint") as session, session.begin():
            session.get(Review, review_id).hubspot_error = str(exc)
        return
    with Session(engine, join_transaction_mode="create_savepoint") as session, session.begin():
        review = session.get(Review, review_id)
        review.hubspot_synced_at, review.hubspot_error = datetime.now(UTC), None


async def sync_review(engine, review_id, settings, slack):
    # Called after the interaction ACK. The saved review is the durable source of truth.
    await asyncio.to_thread(writeback, engine, UUID(str(review_id)), settings)
    with Session(engine, join_transaction_mode="create_savepoint") as session:
        review = session.get(Review, UUID(str(review_id)))
        rec_id = review.recommendation_id
    try:
        data = review_data(engine, rec_id, settings)
        await slack.update_review(data["channel"], data["ts"], data)
    except (SlackError, ValueError) as exc:
        with Session(engine, join_transaction_mode="create_savepoint") as session, session.begin():
            session.get(Review, UUID(str(review_id))).slack_error = str(exc)
    else:
        with Session(engine, join_transaction_mode="create_savepoint") as session, session.begin():
            session.get(Review, UUID(str(review_id))).slack_error = None
