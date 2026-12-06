import json

import httpx
from fastapi.testclient import TestClient
from pydantic import TypeAdapter
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.config import Settings
from app.db import get_session
from app.integrations.hubspot import HubSpotClient
from app.main import create_app
from app.models import Account, Event
from app.schemas import ProductEvent
from scripts.demo_data import DEMO_ACCOUNTS, demo_events
from scripts.generate_dataset import generate
from scripts.replay_events import replay
from scripts.seed_demo import load_mappings, provision_hubspot, seed_accounts
from tests.test_hubspot_spike import DemoHubSpot


def test_dataset_is_reproducible_disjoint_valid_and_unlabeled(tmp_path):
    first, second = tmp_path / "first", tmp_path / "second"
    generate(first)
    generate(second)
    groups = {}
    adapter = TypeAdapter(ProductEvent)
    for split, size in (("dev", 20), ("heldout", 40)):
        name = f"cases_{split}.jsonl"
        assert (first / name).read_bytes() == (second / name).read_bytes()
        cases = [json.loads(line) for line in (first / name).read_text().splitlines()]
        assert len(cases) == size
        groups[split] = {case["account"]["id"] for case in cases}
        assert len(groups[split]) == size
        for case in cases:
            assert "label" not in case and "expected" not in case
            assert case["source"] == "synthetic"
            for event in case["events"]:
                assert adapter.validate_python(event).account_id == case["account"]["id"]
    assert not groups["dev"] & groups["heldout"]
    assert not (groups["dev"] | groups["heldout"]) & {a["id"] for a in DEMO_ACCOUNTS}


def test_generator_preserves_human_label_files(tmp_path):
    labels = tmp_path / "labels_heldout.jsonl"
    labels.write_text("human work must stay intact\n")
    generate(tmp_path)
    assert labels.read_text() == "human work must stay intact\n"


def test_demo_seed_and_replay_are_repeatable(db_connection, db_session):
    seed_accounts(db_connection, {"acct_northstar": {"hubspot_company_id": "mapped-company"}})
    seed_accounts(db_connection, {})
    assert db_session.get(Account, "acct_northstar").hubspot_company_id == "mapped-company"
    assert db_session.scalar(select(func.count()).select_from(Account)) == 2
    app = create_app(Settings(_env_file=None, ingest_api_key="demo-test-key"))

    def override_session():
        with Session(bind=db_connection, join_transaction_mode="create_savepoint") as session:
            yield session

    app.dependency_overrides[get_session] = override_session
    with TestClient(app) as client:
        first = replay(client, "demo-test-key")
        second = replay(client, "demo-test-key")
    assert (first["accepted"], first["duplicate"]) == (12, 1)
    assert (second["accepted"], second["duplicate"]) == (0, 13)
    assert db_session.scalar(select(func.count()).select_from(Event)) == len(demo_events()) == 12


def test_live_seed_reuses_spike_comparison_and_creates_no_positive_task(tmp_path):
    fake = DemoHubSpot()
    state, spike = tmp_path / "demo.json", tmp_path / "spike.json"
    with HubSpotClient(
        "test-token", "2026-09", transport=httpx.MockTransport(fake.handle)
    ) as client:
        first = provision_hubspot(client, state, spike)
        second = provision_hubspot(client, state, spike)
    assert first == second == load_mappings(state, spike)
    assert (
        first["acct_northstar"]["hubspot_company_id"]
        != first["acct_northstar_existing_task"]["hubspot_company_id"]
    )
    assert fake.creates.count("companies") == fake.creates.count("contacts") == 2
    assert fake.creates.count("tasks") == 1
