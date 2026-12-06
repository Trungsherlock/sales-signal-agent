from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from datetime import UTC, datetime
from threading import Barrier
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import delete, func, insert, select
from sqlalchemy.orm import Session

from app.config import Settings, get_settings
from app.db import get_session
from app.integrations.hubspot import HubSpotClient
from app.integrations.slack import SlackClient
from app.main import create_app
from app.models import Account, Event

KEY = "test-ingestion-key"
HEADERS = {"X-API-Key": KEY}
BASELINE = datetime(2026, 11, 1, tzinfo=UTC)


def event_payload(account_id="acct_test", event_id="evt_test"):
    return {
        "event_id": event_id,
        "account_id": account_id,
        "user_id": "usr_test",
        "event_type": "plan_limit_hit",
        "occurred_at": "2026-11-10T15:00:00Z",
        "properties": {"feature": "exports", "limit": 10, "period": "calendar_month"},
    }


def no_external_calls(*args, **kwargs):
    raise AssertionError("Ingestion must not call HubSpot, Slack, or an LLM.")


@pytest.fixture
def ingestion_client(db_session, db_connection, monkeypatch):
    db_session.add(Account(id="acct_test", name="Test", plan="free", baseline_at=BASELINE))
    db_session.flush()
    monkeypatch.setattr(HubSpotClient, "request", no_external_calls)
    monkeypatch.setattr(SlackClient, "call", no_external_calls)
    app = create_app(Settings(_env_file=None, ingest_api_key=KEY))

    def override_session():
        with Session(bind=db_connection, join_transaction_mode="create_savepoint") as session:
            yield session

    app.dependency_overrides[get_session] = override_session
    with TestClient(app) as client:
        yield client


def test_new_event_stores_facts_and_server_receipt_time(ingestion_client, db_session):
    result = ingestion_client.post("/v1/events", json=event_payload(), headers=HEADERS)
    assert result.status_code == 201
    assert result.json() == {"event_id": "evt_test", "status": "accepted"}
    stored = db_session.get(Event, "evt_test")
    assert stored.occurred_at == datetime(2026, 11, 10, 15, tzinfo=UTC)
    assert stored.received_at.tzinfo is not None
    assert stored.received_at > stored.occurred_at
    assert stored.properties == event_payload()["properties"]
    assert len(stored.payload_hash) == 64
    assert stored.processed_at is None


def test_exact_duplicate_keeps_one_row_and_original_receipt(ingestion_client, db_session):
    # §14: Same event submitted twice.
    first = ingestion_client.post("/v1/events", json=event_payload(), headers=HEADERS)
    original = db_session.get(Event, "evt_test")
    original_received = original.received_at
    second = ingestion_client.post("/v1/events", json=event_payload(), headers=HEADERS)
    db_session.expire_all()
    assert (first.status_code, second.status_code) == (201, 200)
    assert second.json()["status"] == "duplicate"
    assert db_session.scalar(select(func.count()).select_from(Event)) == 1
    assert db_session.get(Event, "evt_test").received_at == original_received


def test_same_id_changed_payload_conflicts_without_overwriting(ingestion_client, db_session):
    # §14: Same ID with changed payload.
    ingestion_client.post("/v1/events", json=event_payload(), headers=HEADERS)
    changed = event_payload()
    changed["properties"]["limit"] = 20
    assert ingestion_client.post("/v1/events", json=changed, headers=HEADERS).status_code == 409
    assert db_session.get(Event, "evt_test").properties["limit"] == 10


def test_unknown_account_does_not_create_event(ingestion_client, db_session):
    response = ingestion_client.post("/v1/events", json=event_payload("unknown"), headers=HEADERS)
    assert response.status_code == 422
    assert db_session.scalar(select(func.count()).select_from(Event)) == 0


@pytest.mark.parametrize(
    "properties,event_type",
    [
        ({"feature": "exports", "period": "calendar_month"}, "plan_limit_hit"),
        ({"feature": "exports", "limit": 10}, "plan_limit_hit"),
        ({"limit": 10, "period": "calendar_month"}, "plan_limit_hit"),
        ({}, "teammate_invited"),
        ({}, "teammate_joined"),
        ({}, "feature_used"),
        ({"feature": "exports", "limit": True, "period": "calendar_month"}, "plan_limit_hit"),
        ({"feature": "exports", "limit": "10", "period": "calendar_month"}, "plan_limit_hit"),
        ({"feature": "exports", "limit": 0, "period": "calendar_month"}, "plan_limit_hit"),
        ({"invite_id": " "}, "teammate_invited"),
        ({}, "unsupported_event"),
    ],
)
def test_invalid_event_contract_rejected(ingestion_client, db_session, properties, event_type):
    payload = event_payload()
    payload.update(properties=properties, event_type=event_type)
    assert ingestion_client.post("/v1/events", json=payload, headers=HEADERS).status_code == 422
    assert db_session.scalar(select(func.count()).select_from(Event)) == 0


@pytest.mark.parametrize("headers", [{}, {"X-API-Key": "wrong"}])
def test_missing_or_bad_api_key_cannot_store_event(ingestion_client, db_session, headers):
    result = ingestion_client.post("/v1/events", json=event_payload(), headers=headers)
    assert result.status_code == 401
    assert db_session.scalar(select(func.count()).select_from(Event)) == 0


def test_unconfigured_api_key_fails_closed():
    with TestClient(create_app(Settings(_env_file=None, ingest_api_key=""))) as client:
        assert client.post("/v1/events", json=event_payload(), headers=HEADERS).status_code == 401


def test_non_utc_timestamp_is_normalized_and_equivalent_time_is_duplicate(
    ingestion_client, db_session
):
    original = event_payload()
    original["occurred_at"] = "2026-11-10T09:00:00-06:00"
    assert ingestion_client.post("/v1/events", json=original, headers=HEADERS).status_code == 201
    assert (
        ingestion_client.post("/v1/events", json=event_payload(), headers=HEADERS).status_code
        == 200
    )
    stored = db_session.get(Event, "evt_test")
    assert stored.occurred_at == datetime(2026, 11, 10, 15, tzinfo=UTC)


def test_naive_timestamp_is_rejected(ingestion_client):
    payload = event_payload()
    payload["occurred_at"] = "2026-11-10T15:00:00"
    assert ingestion_client.post("/v1/events", json=payload, headers=HEADERS).status_code == 422


def test_reordered_json_and_nested_properties_are_duplicates(ingestion_client, db_session):
    original = event_payload()
    original["properties"]["context"] = {"beta": 2, "alpha": "café"}
    ingestion_client.post("/v1/events", json=original, headers=HEADERS)
    reordered = dict(reversed(list(original.items())))
    reordered["properties"] = dict(reversed(list(original["properties"].items())))
    reordered["properties"]["context"] = {"alpha": "café", "beta": 2}
    assert ingestion_client.post("/v1/events", json=reordered, headers=HEADERS).status_code == 200
    assert db_session.get(Event, "evt_test").properties["context"]["alpha"] == "café"
    changed = deepcopy(original)
    changed["properties"]["context"]["beta"] = 3
    assert ingestion_client.post("/v1/events", json=changed, headers=HEADERS).status_code == 409


@pytest.mark.parametrize(
    "event_type,properties",
    [
        ("teammate_invited", {"invite_id": "invite_1"}),
        ("teammate_joined", {"invite_id": "invite_1"}),
        ("feature_used", {"feature": "exports"}),
    ],
)
def test_other_supported_events_are_accepted(ingestion_client, event_type, properties):
    payload = event_payload()
    payload.update(event_type=event_type, properties=properties)
    assert ingestion_client.post("/v1/events", json=payload, headers=HEADERS).status_code == 201


def test_client_cannot_spoof_received_time(ingestion_client):
    payload = event_payload()
    payload["received_at"] = "2020-01-01T00:00:00Z"
    assert ingestion_client.post("/v1/events", json=payload, headers=HEADERS).status_code == 422


def test_concurrent_duplicates_commit_exactly_one_event(db_engine, monkeypatch):
    # Independent connections must observe committed data for this race test.
    # Only these randomly identified test rows are committed, then deleted in finally.
    account_id, event_id = f"acct_race_{uuid4().hex}", f"evt_race_{uuid4().hex}"
    with db_engine.begin() as connection:
        connection.execute(
            insert(Account).values(id=account_id, name="Race", plan="free", baseline_at=BASELINE)
        )
    settings = Settings(
        _env_file=None, ingest_api_key=KEY, database_url=get_settings().database_url_test
    )
    monkeypatch.setattr(HubSpotClient, "request", no_external_calls)
    monkeypatch.setattr(SlackClient, "call", no_external_calls)
    barrier = Barrier(4)
    try:
        with TestClient(create_app(settings)) as client:

            def send():
                barrier.wait(timeout=10)
                return client.post(
                    "/v1/events", json=event_payload(account_id, event_id), headers=HEADERS
                ).status_code

            with ThreadPoolExecutor(max_workers=4) as pool:
                codes = list(pool.map(lambda _: send(), range(4)))
        assert sorted(codes) == [200, 200, 200, 201]
        with db_engine.connect() as connection:
            assert (
                connection.scalar(
                    select(func.count()).select_from(Event).where(Event.event_id == event_id)
                )
                == 1
            )
    finally:
        with db_engine.begin() as connection:
            connection.execute(delete(Event).where(Event.account_id == account_id))
            connection.execute(delete(Account).where(Account.id == account_id))
