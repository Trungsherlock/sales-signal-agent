"""Seed two local demo accounts; --hubspot also provisions their real demo mappings."""

import argparse
import json
import sys
from datetime import UTC, datetime
from pathlib import Path

from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.exc import SQLAlchemyError

from app.config import get_settings
from app.db import make_engine
from app.integrations.hubspot import HubSpotClient, HubSpotError
from app.models import Account
from scripts.demo_data import BASELINE_AT, DEMO_ACCOUNTS, DEMO_IDENTITY
from scripts.spike_hubspot import ensure_record, run_spike, save_state

STATE_PATH = Path(".local/demo-hubspot.json")
SPIKE_STATE_PATH = Path(".local/hubspot-spike.json")


def load_mappings(state_path=STATE_PATH, spike_path=SPIKE_STATE_PATH) -> dict:
    mappings = {}
    if state_path.exists():
        state = json.loads(state_path.read_text(encoding="utf-8"))
        if state.get("verified_at"):
            mappings.update(state.get("mappings", {}))
    if spike_path.exists():
        state = json.loads(spike_path.read_text(encoding="utf-8"))
        if state.get("verified_at") and not state.get("pending_create"):
            mappings["acct_northstar_existing_task"] = {
                "hubspot_company_id": state["company_id"],
                "hubspot_contact_id": state["contact_id"],
                "hubspot_owner_id": state["owner_id"],
            }
    return mappings


def provision_hubspot(client, state_path=STATE_PATH, spike_path=SPIKE_STATE_PATH, owner_id=None):
    # Reuse the integration-check task as the comparison account's existing open task.
    comparison = run_spike(client, spike_path, owner_id)
    state = (
        json.loads(state_path.read_text(encoding="utf-8"))
        if state_path.exists()
        else {"api_version": client.version}
    )
    if state["api_version"] != client.version:
        raise HubSpotError(
            "Saved demo mappings use a different API version; inspect the state first."
        )
    save_state(state_path, state)
    identity = DEMO_IDENTITY["positive"]
    for object_type, prop, value, key, properties in (
        (
            "companies",
            "domain",
            identity["domain"],
            "company_id",
            {"name": identity["name"], "domain": identity["domain"]},
        ),
        (
            "contacts",
            "email",
            identity["email"],
            "contact_id",
            {"firstname": "Maya", "lastname": "Demo", "email": identity["email"]},
        ),
    ):
        if not state.get(key):
            found = client.find(object_type, prop, value)
            if found:
                state[key] = str(found["id"])
                if state.get("pending_create") == key:
                    state.pop("pending_create")
                save_state(state_path, state)
        ensure_record(client, state, state_path, object_type, key, properties)
    client.associate(
        "contacts",
        state["contact_id"],
        "companies",
        state["company_id"],
        client.association_type("contacts", "companies"),
    )
    client.get("companies", state["company_id"], ["name", "domain"])
    client.get("contacts", state["contact_id"], ["email"])
    state["mappings"] = {
        "acct_northstar": {
            "hubspot_company_id": state["company_id"],
            "hubspot_contact_id": state["contact_id"],
            "hubspot_owner_id": comparison["owner_id"],
        },
        "acct_northstar_existing_task": {
            "hubspot_company_id": comparison["company_id"],
            "hubspot_contact_id": comparison["contact_id"],
            "hubspot_owner_id": comparison["owner_id"],
        },
    }
    state["comparison_task_id"] = comparison["task_id"]
    state["verified_at"] = datetime.now(UTC).isoformat()
    save_state(state_path, state)
    return state["mappings"]


def seed_accounts(connection, mappings: dict) -> list[str]:
    for account in DEMO_ACCOUNTS:
        values = {
            **account,
            "plan": "free",
            "baseline_accepted_members": 3,
            "baseline_pending_invite_ids": [],
            "baseline_at": BASELINE_AT,
            **mappings.get(account["id"], {}),
        }
        statement = insert(Account).values(**values)
        # An offline rerun must not clear existing live mappings.
        connection.execute(
            statement.on_conflict_do_update(
                index_elements=[Account.id],
                set_={key: value for key, value in values.items() if key != "id"},
            )
        )
    return [account["id"] for account in DEMO_ACCOUNTS]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--hubspot", action="store_true")
    parser.add_argument(
        "--owner-id", help="Use an active HubSpot owner ID if there is more than one"
    )
    args = parser.parse_args()
    settings = get_settings()
    engine = None
    try:
        if not settings.demo_mode:
            raise ValueError("Demo seeding requires DEMO_MODE=true.")
        mappings = load_mappings()
        if args.hubspot:
            with HubSpotClient(
                settings.hubspot_access_token.get_secret_value(), settings.hubspot_api_version
            ) as client:
                mappings = provision_hubspot(client, owner_id=args.owner_id)
        engine = make_engine(settings)
        with engine.begin() as connection:
            ids = seed_accounts(connection, mappings)
        print(json.dumps({"seeded_accounts": ids, "mapped_accounts": sorted(mappings)}, indent=2))
        if "acct_northstar" not in mappings:
            print("Local seed ready. Run with --hubspot before the live recommendation demo.")
    except (ValueError, OSError, HubSpotError) as exc:
        print(f"Demo seed failed: {exc}", file=sys.stderr)
        raise SystemExit(1) from None
    except SQLAlchemyError:
        print("Demo seed failed: check PostgreSQL and run alembic upgrade head.", file=sys.stderr)
        raise SystemExit(1) from None
    finally:
        if engine is not None:
            engine.dispose()


if __name__ == "__main__":
    main()
