from datetime import UTC, datetime
from uuid import uuid4

import pytest
from alembic import command
from alembic.autogenerate import compare_metadata
from alembic.migration import MigrationContext
from sqlalchemy import inspect, text
from sqlalchemy.exc import IntegrityError

from app.config import Settings
from app.models import Account, Base, DeliveryJob, Recommendation, Review, SignalRun
from scripts.setup_test_db import test_database_url as validated_test_url
from tests.conftest import migration_config


@pytest.fixture
def recommendation(db_session):
    account = Account(
        id="acct_constraints",
        name="Constraints",
        plan="free",
        baseline_at=datetime(2026, 11, 1, tzinfo=UTC),
    )
    db_session.add(account)
    db_session.flush()
    run = SignalRun(
        account_id=account.id, as_of=datetime(2026, 11, 10, tzinfo=UTC), rule_version="v1"
    )
    db_session.add(run)
    db_session.flush()
    rec = Recommendation(
        account_id=account.id,
        signal_run_id=run.id,
        assessment_state="recommend_review",
        generation_status="succeeded",
        review_state="awaiting_review",
    )
    db_session.add(rec)
    db_session.flush()
    return rec


def test_only_one_awaiting_review_per_account(db_session, recommendation):
    # §14: Database prevents competing open recommendations.
    assert recommendation.marker == f"SSA-REC-{recommendation.id}"
    with pytest.raises(IntegrityError), db_session.begin_nested():
        db_session.add(
            Recommendation(
                account_id=recommendation.account_id,
                signal_run_id=recommendation.signal_run_id,
                review_state="awaiting_review",
            )
        )
        db_session.flush()
    # History and incomplete/suppressed assessments do not block a new review.
    recommendation.review_state = "approved"
    db_session.flush()
    db_session.add_all(
        [
            Recommendation(
                account_id=recommendation.account_id,
                signal_run_id=recommendation.signal_run_id,
                review_state="awaiting_review",
            ),
            Recommendation(
                account_id=recommendation.account_id,
                signal_run_id=recommendation.signal_run_id,
                assessment_state="suppressed",
            ),
        ]
    )
    db_session.flush()


def test_one_terminal_review_per_draft_version(db_session, recommendation):
    # §14: Database is the second safety net for double-clicks/old versions.
    values = {
        "recommendation_id": recommendation.id,
        "draft_version": 1,
        "reviewer_id": "U_TEST",
        "reviewer_role": "author",
        "decision": "approved",
    }
    db_session.add(Review(**values))
    db_session.flush()
    with pytest.raises(IntegrityError), db_session.begin_nested():
        db_session.add(Review(**values))
        db_session.flush()


def test_delivery_job_key_is_unique_and_state_is_separate(db_session, recommendation):
    values = {
        "recommendation_id": recommendation.id,
        "destination": "hubspot",
        "operation": "create_task",
    }
    job = DeliveryJob(**values, status="retryable_failed")
    db_session.add(job)
    db_session.flush()
    with pytest.raises(IntegrityError), db_session.begin_nested():
        db_session.add(DeliveryJob(**values))
        db_session.flush()
    assert recommendation.review_state == "awaiting_review"
    assert recommendation.assessment_state == "recommend_review"
    assert recommendation.generation_status == "succeeded"


@pytest.mark.parametrize(
    "column,value",
    [
        ("assessment_state", "approved"),
        ("review_state", "succeeded"),
        ("generation_status", "rejected"),
        ("draft_version", 0),
    ],
)
def test_invalid_workflow_states_are_rejected_by_database(
    db_session, recommendation, column, value
):
    with pytest.raises(IntegrityError), db_session.begin_nested():
        setattr(recommendation, column, value)
        db_session.flush()


def test_migration_matches_models(db_connection):
    context = MigrationContext.configure(db_connection, opts={"compare_server_default": True})
    assert compare_metadata(context, Base.metadata) == []


def test_upgrade_downgrade_and_upgrade_on_empty_schema(db_connection):
    # This randomly named schema lives only in the test database's rolled-back transaction.
    schema = "migration_test_" + uuid4().hex
    db_connection.execute(text(f'CREATE SCHEMA "{schema}"'))
    db_connection.execute(text(f'SET LOCAL search_path TO "{schema}"'))
    config = migration_config(db_connection)
    command.upgrade(config, "head")
    assert set(Base.metadata.tables) <= set(inspect(db_connection).get_table_names(schema=schema))
    command.downgrade(config, "base")
    assert set(inspect(db_connection).get_table_names(schema=schema)) == {"alembic_version"}
    command.upgrade(config, "head")
    assert set(Base.metadata.tables) <= set(inspect(db_connection).get_table_names(schema=schema))


@pytest.mark.parametrize("name", ["sales_signal", "postgres", ""])
def test_test_database_guard_refuses_application_and_non_test_names(name):
    settings = Settings(
        _env_file=None,
        database_url="postgresql+psycopg://localhost/sales_signal",
        database_url_test=f"postgresql+psycopg://localhost/{name}",
    )
    with pytest.raises(ValueError):
        validated_test_url(settings)
