import asyncio
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from threading import Barrier
from unittest.mock import AsyncMock
from uuid import UUID, uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import delete, func, select
from sqlalchemy.orm import Session

from app.config import Settings
from app.integrations.hubspot import HubSpotError
from app.integrations.slack import SlackError, review_blocks, review_modal
from app.main import create_app
from app.models import Account, Recommendation, Review, SignalRun
from app.services.reviews import (
    ReviewConflict,
    post_recommendation,
    review_data,
    save_decision,
    sync_review,
    writeback,
)
from tests.test_slack_spike import SECRET, signed_request


def settings():
    return Settings(
        _env_file=None,
        slack_bot_token="test",
        slack_signing_secret=SECRET,
        slack_team_id="T_DEMO",
        slack_channel_id="C_REVIEW",
        slack_reviewer_ids="U_REVIEWER",
        hubspot_portal_id="123",
        demo_mode=True,
    )


@pytest.fixture
def recommendation(db_connection):
    with Session(db_connection) as session, session.begin():
        account = Account(
            id="review_test",
            name="Review account",
            plan="free",
            baseline_at=datetime(2026, 12, 1, tzinfo=UTC),
            hubspot_company_id="456",
        )
        session.add(account)
        session.flush()
        run = SignalRun(account_id=account.id, as_of=datetime.now(UTC), rule_version="test")
        session.add(run)
        session.flush()
        rec = Recommendation(
            account_id=account.id,
            signal_run_id=run.id,
            assessment_state="recommend_review",
            generation_status="succeeded",
            review_state="awaiting_review",
            subject="Original subject",
            email_draft="Original draft",
            why_now="Two blocked exports",
            evidence_ids=["evt1", "evt2"],
            hubspot_task_id="task",
            slack_channel_id="C_REVIEW",
            slack_message_ts="123.456",
        )
        session.add(rec)
        session.flush()
        rec_id = rec.id
    return rec_id


def button(rec_id, action="approve", version=1):
    return {
        "type": "block_actions",
        "team": {"id": "T_DEMO"},
        "user": {"id": "U_REVIEWER"},
        "channel": {"id": "C_REVIEW"},
        "message": {"ts": "123.456"},
        "trigger_id": "trigger",
        "actions": [{"action_id": f"review_{action}", "value": f"{rec_id}:{version}"}],
    }


def submission(
    rec_id, action="edit", subject="Original subject", draft="Original draft", reason=None
):
    return {
        "type": "view_submission",
        "team": {"id": "T_DEMO"},
        "user": {"id": "U_REVIEWER"},
        "view": {
            "callback_id": f"review_{action}_modal",
            "private_metadata": f"{rec_id}:1",
            "state": {
                "values": {
                    "subject": {"value": {"value": subject}},
                    "draft": {"value": {"value": draft}},
                    "reason": {"value": {"value": reason}},
                }
            },
        },
    }


@pytest.fixture
def review_app(db_connection, recommendation, monkeypatch):
    app = create_app(settings())

    # Assert persistence inside the deferred function: a decision must exist before delivery.
    async def saved_before_delivery(engine, review_id, config, slack):
        with Session(engine) as session:
            assert session.get(Review, UUID(review_id)) is not None

    sync = AsyncMock(side_effect=saved_before_delivery)
    monkeypatch.setattr("app.api.reviews.sync_review", sync)
    with TestClient(app) as client:
        original_engine = app.state.db_engine
        app.state.db_engine = db_connection
        app.state.slack_client.open_review_modal = AsyncMock(return_value={"view": {"id": "view"}})
        try:
            yield client, app.state.slack_client, sync
        finally:
            app.state.db_engine = original_engine


def test_approve_is_durable_and_double_click_has_no_second_writeback(
    db_connection,
    recommendation,
    review_app,
):
    client, _, sync = review_app
    assert signed_request(client, button(recommendation)).status_code == 200
    response = signed_request(client, button(recommendation))
    assert "already reviewed" in response.json()["text"]
    with Session(db_connection) as session:
        rec = session.get(Recommendation, recommendation)
        review = session.scalar(select(Review))
        assert rec.review_state == review.decision == "approved"
        assert rec.reviewed_at and review.reviewer_id == "U_REVIEWER"
        assert review.edited_text == "Original draft"
        assert session.scalar(select(func.count()).select_from(Review)) == 1
    assert sync.await_count == 1


@pytest.mark.parametrize("action", ["edit", "reject"])
def test_opening_or_abandoning_modal_does_not_record_decision(
    db_connection,
    recommendation,
    review_app,
    action,
):
    client, slack, sync = review_app
    assert signed_request(client, button(recommendation, action)).status_code == 200
    data = slack.open_review_modal.call_args.args[1]
    assert data["subject"] == "Original subject" and data["email_draft"] == "Original draft"
    with Session(db_connection) as session:
        assert session.scalar(select(func.count()).select_from(Review)) == 0
        assert session.get(Recommendation, recommendation).review_state == "awaiting_review"
    sync.assert_not_awaited()


@pytest.mark.parametrize(
    "draft,decision", [("Original draft", "approved"), ("Edited draft", "edited_approved")]
)
def test_edit_submission_preserves_original_and_saves_final_draft(
    db_connection,
    recommendation,
    review_app,
    draft,
    decision,
):
    client, _, sync = review_app
    assert signed_request(client, submission(recommendation, draft=draft)).json() == {
        "response_action": "clear"
    }
    with Session(db_connection) as session:
        rec = session.get(Recommendation, recommendation)
        review = session.scalar(select(Review))
        assert rec.review_state == review.decision == decision
        assert rec.email_draft == "Original draft"
        assert review.edited_text == draft
    sync.assert_awaited_once()


@pytest.mark.parametrize("reason", [None, "Too early"])
def test_reject_submission_records_optional_reason(
    db_connection, recommendation, review_app, reason
):
    client, _, _ = review_app
    assert signed_request(
        client, submission(recommendation, action="reject", reason=reason)
    ).json() == {"response_action": "clear"}
    with Session(db_connection) as session:
        review = session.scalar(select(Review))
        assert review.decision == "rejected" and review.reason == reason
        assert review.edited_text is None


def test_replayed_modal_cannot_replace_first_decision(db_connection, recommendation, review_app):
    client, _, sync = review_app
    assert signed_request(client, submission(recommendation, draft="First edit")).json() == {
        "response_action": "clear",
    }
    assert (
        signed_request(client, submission(recommendation, draft="Second edit")).json()[
            "response_action"
        ]
        == "errors"
    )
    with Session(db_connection) as session:
        assert session.scalar(select(Review)).edited_text == "First edit"
    assert sync.await_count == 1


def test_competing_decisions_accept_one_review(db_engine):
    # Commit only isolated random test rows so independent sessions can race.
    account_id, run_id, rec_id = f"review_race_{uuid4().hex}", uuid4(), uuid4()
    with Session(db_engine) as session, session.begin():
        session.add(Account(id=account_id, name="Race", plan="free", baseline_at=datetime.now(UTC)))
        session.flush()
        session.add(
            SignalRun(
                id=run_id, account_id=account_id, as_of=datetime.now(UTC), rule_version="test"
            )
        )
        session.flush()
        session.add(
            Recommendation(
                id=rec_id,
                account_id=account_id,
                signal_run_id=run_id,
                assessment_state="recommend_review",
                generation_status="succeeded",
                review_state="awaiting_review",
                subject="Subject",
                email_draft="Draft",
                hubspot_task_id="task",
                slack_channel_id="C_REVIEW",
                slack_message_ts="123.456",
            )
        )
    barrier = Barrier(2)

    def decide(action):
        barrier.wait(timeout=10)
        try:
            save_decision(db_engine, rec_id, 1, "U_REVIEWER", action)
            return "accepted"
        except ReviewConflict:
            return "conflict"

    try:
        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(decide, ("approve", "reject")))
        assert sorted(results) == ["accepted", "conflict"]
        with Session(db_engine) as session:
            reviews = list(
                session.scalars(select(Review).where(Review.recommendation_id == rec_id))
            )
            assert len(reviews) == 1
            assert session.get(Recommendation, rec_id).review_state == reviews[0].decision
    finally:
        with db_engine.begin() as connection:
            connection.execute(delete(Review).where(Review.recommendation_id == rec_id))
            connection.execute(delete(Recommendation).where(Recommendation.id == rec_id))
            connection.execute(delete(SignalRun).where(SignalRun.id == run_id))
            connection.execute(delete(Account).where(Account.id == account_id))


@pytest.mark.parametrize("problem", ["signature", "reviewer", "version", "channel", "message"])
def test_untrusted_or_stale_buttons_cannot_change_decision(
    db_connection,
    recommendation,
    review_app,
    problem,
):
    client, _, sync = review_app
    payload = button(recommendation, version=2 if problem == "version" else 1)
    if problem == "reviewer":
        payload["user"]["id"] = "U_OTHER"
    if problem == "channel":
        payload["channel"]["id"] = "C_OTHER"
    if problem == "message":
        payload["message"]["ts"] = "different"
    response = signed_request(client, payload, secret="bad" if problem == "signature" else SECRET)
    assert response.status_code in (200, 401, 403)
    with Session(db_connection) as session:
        assert session.scalar(select(func.count()).select_from(Review)) == 0
    sync.assert_not_awaited()


def test_invalid_modal_shows_field_error_and_preserves_review(
    db_connection, recommendation, review_app
):
    client, _, sync = review_app
    response = signed_request(client, submission(recommendation, subject=" "))
    assert response.json()["response_action"] == "errors"
    with Session(db_connection) as session:
        assert session.scalar(select(func.count()).select_from(Review)) == 0
    sync.assert_not_awaited()


def test_post_is_reused_and_uncertain_post_is_not_repeated(db_connection, recommendation):
    with Session(db_connection) as session, session.begin():
        rec = session.get(Recommendation, recommendation)
        rec.slack_channel_id = rec.slack_message_ts = None
    slack = AsyncMock()
    slack.auth_test.return_value = {"team_id": "T_DEMO"}
    slack.post_review.return_value = {"channel": "C_REVIEW", "ts": "123.456"}
    result = asyncio.run(post_recommendation(db_connection, recommendation, settings(), slack))
    assert not result["reused"]
    assert asyncio.run(post_recommendation(db_connection, recommendation, settings(), slack))[
        "reused"
    ]
    assert slack.post_review.await_count == 1


def test_uncertain_post_blocks_new_attempt(db_connection, recommendation):
    with Session(db_connection) as session, session.begin():
        rec = session.get(Recommendation, recommendation)
        rec.slack_channel_id = rec.slack_message_ts = None
    slack = AsyncMock()
    slack.auth_test.return_value = {"team_id": "T_DEMO"}
    slack.post_review.side_effect = SlackError("Post response unavailable.")
    with pytest.raises(SlackError):
        asyncio.run(post_recommendation(db_connection, recommendation, settings(), slack))
    with pytest.raises(ReviewConflict):
        asyncio.run(post_recommendation(db_connection, recommendation, settings(), slack))
    assert slack.post_review.await_count == 1


class CRM:
    def __init__(self, marker):
        self.marker, self.fail, self.bodies = marker, False, []

    def get(self, *args):
        return {"properties": {"hs_task_body": self.marker}}

    def update_task(self, task_id, body):
        if self.fail:
            raise HubSpotError("HubSpot temporarily unavailable.")
        self.bodies.append(body)


@pytest.mark.parametrize("action", ["approve", "edit", "reject"])
def test_writeback_failure_retains_decision_and_retry_uses_saved_result(
    db_connection,
    recommendation,
    action,
):
    review_id = UUID(
        save_decision(
            db_connection,
            recommendation,
            1,
            "U_REVIEWER",
            action,
            subject="Final subject",
            draft="Final draft <script>",
            reason="Too early",
        )
    )
    with Session(db_connection) as session:
        crm = CRM(session.get(Recommendation, recommendation).marker)
    crm.fail = True
    writeback(db_connection, review_id, settings(), crm)
    with Session(db_connection) as session:
        saved = session.get(Review, review_id)
        assert saved.hubspot_error and saved.hubspot_synced_at is None
        assert session.get(Recommendation, recommendation).review_state != "awaiting_review"
    crm.fail = False
    writeback(db_connection, review_id, settings(), crm)
    writeback(db_connection, review_id, settings(), crm)
    assert len(crm.bodies) == 1
    body = crm.bodies[0]
    assert "U_REVIEWER" in body and "Reviewed at:" in body
    if action == "edit":
        assert "Final draft &lt;script&gt;" in body
    if action == "reject":
        assert "Too early" in body and "Approved draft" not in body
    with Session(db_connection) as session:
        saved = session.get(Review, review_id)
        assert saved.hubspot_synced_at and saved.hubspot_error is None


def test_marker_mismatch_does_not_overwrite_task(db_connection, recommendation):
    review_id = UUID(save_decision(db_connection, recommendation, 1, "U_REVIEWER", "approve"))
    crm = CRM("another task")
    writeback(db_connection, review_id, settings(), crm)
    assert not crm.bodies
    with Session(db_connection) as session:
        assert "marker mismatch" in session.get(Review, review_id).hubspot_error


def test_slack_update_failure_is_saved_and_retry_removes_buttons(
    db_connection,
    recommendation,
    monkeypatch,
):
    review_id = UUID(save_decision(db_connection, recommendation, 1, "U_REVIEWER", "approve"))
    with Session(db_connection) as session:
        crm = CRM(session.get(Recommendation, recommendation).marker)
    original = writeback
    monkeypatch.setattr(
        "app.services.reviews.writeback",
        lambda engine, review, config: original(engine, review, config, crm),
    )
    slack = AsyncMock()
    slack.update_review.side_effect = SlackError("Update unavailable.")
    asyncio.run(sync_review(db_connection, review_id, settings(), slack))
    with Session(db_connection) as session:
        assert session.get(Review, review_id).slack_error
    slack.update_review.side_effect = None
    asyncio.run(sync_review(db_connection, review_id, settings(), slack))
    assert len(crm.bodies) == 1
    data = slack.update_review.call_args.args[2]
    assert "HubSpot synced" in data["status"]
    elements = review_blocks(data)[-1]["elements"]
    assert [e["action_id"] for e in elements] == ["review_hubspot"]


def test_review_rendering_uses_plain_text_and_prefilled_modal(db_connection, recommendation):
    data = review_data(db_connection, recommendation, settings())
    data["email_draft"] = "<!channel> & <example>"
    blocks = review_blocks(data)
    assert all(
        block["text"]["type"] == "plain_text" for block in blocks if block["type"] == "section"
    )
    modal = review_modal(data, "edit")
    assert modal["blocks"][1]["element"]["initial_value"] == data["email_draft"]
    assert modal["private_metadata"] == f"{recommendation}:1"
