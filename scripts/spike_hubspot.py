"""Create/read/update one fictional CRM task in a dedicated demo account."""

import argparse
import json
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import uuid4

from app.config import get_settings
from app.integrations.hubspot import HubSpotClient, HubSpotError
from scripts.demo_data import DEMO_IDENTITY

COMPANY_NAME = DEMO_IDENTITY["comparison"]["name"]
DEMO_DOMAIN = DEMO_IDENTITY["comparison"]["domain"]
DEMO_EMAIL = DEMO_IDENTITY["comparison"]["email"]


def save_state(path: Path, state: dict):
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_suffix(".tmp")
    temp.write_text(json.dumps(state, indent=2) + "\n", encoding="utf-8")
    temp.replace(path)


def ensure_record(client, state, path, object_type, key, properties, associations=None):
    if state.get(key):
        return state[key]
    if state.get("pending_create"):
        raise HubSpotError(
            f"Unresolved create for {state['pending_create']}. Inspect HubSpot and recover "
            "the ID in the state file before clearing pending_create. Do not blindly rerun creates."
        )
    state["pending_create"] = key
    save_state(path, state)
    result = client.create(object_type, properties, associations)
    if not result.get("id"):
        raise HubSpotError("Create response is missing its ID; inspect HubSpot before retrying.")
    state[key] = str(result["id"])
    state.pop("pending_create")
    save_state(path, state)
    return state[key]


def run_spike(client: HubSpotClient, path: Path, owner_id: str | None) -> dict:
    state = (
        json.loads(path.read_text(encoding="utf-8"))
        if path.exists()
        else {"marker": f"SSA-SETUP-{uuid4().hex}", "api_version": client.version}
    )
    if state["api_version"] != client.version:
        raise HubSpotError("The saved spike uses another API version; inspect its state first.")
    save_state(path, state)
    owners = [o for o in client.owners() if not o.get("archived") and o.get("userId") is not None]
    chosen = owner_id or state.get("owner_id")
    if not chosen and len(owners) == 1:
        chosen = str(owners[0]["id"])
    if not chosen or chosen not in {str(o["id"]) for o in owners}:
        raise HubSpotError("Choose an active owner with --list-owners, then pass --owner-id <id>.")
    state["owner_id"] = chosen
    kinds = {
        f"{source}->{target}": client.association_type(source, target)
        for source, target in (
            ("contacts", "companies"),
            ("tasks", "companies"),
            ("tasks", "contacts"),
        )
    }
    state["association_types"] = kinds
    save_state(path, state)

    # Search the deterministic fictional identity before creating. Never select real contacts.
    for object_type, prop, value, key in (
        ("companies", "domain", DEMO_DOMAIN, "company_id"),
        ("contacts", "email", DEMO_EMAIL, "contact_id"),
    ):
        if not state.get(key):
            found = client.find(object_type, prop, value)
            if found:
                state[key] = str(found["id"])
                if state.get("pending_create") == key:
                    state.pop("pending_create")
                save_state(path, state)
        properties = (
            {"name": COMPANY_NAME, "domain": DEMO_DOMAIN}
            if object_type == "companies"
            else {"email": DEMO_EMAIL, "firstname": "Maya", "lastname": "Demo"}
        )
        ensure_record(client, state, path, object_type, key, properties)
    client.associate(
        "contacts",
        state["contact_id"],
        "companies",
        state["company_id"],
        kinds["contacts->companies"],
    )
    client.get("companies", state["company_id"], ["name", "domain"])
    client.get("contacts", state["contact_id"], ["email", "firstname"])

    matches = client.tasks_by_marker(state["company_id"], state["marker"])
    if len(matches) > 1:
        raise HubSpotError("Multiple tasks match this marker; manual reconciliation required.")
    if matches:
        if state.get("task_id") and state["task_id"] != str(matches[0]["id"]):
            raise HubSpotError("Saved task ID does not match the associated task.")
        state["task_id"] = str(matches[0]["id"])
        if state.get("pending_create") == "task_id":
            state.pop("pending_create")
        save_state(path, state)

    initial_body = f"{state['marker']}\nIntegration check. Fictional demo; no outreach is sent."
    task_id = ensure_record(
        client,
        state,
        path,
        "tasks",
        "task_id",
        {
            "hs_task_subject": "[SSA Demo] Review Northstar Studio",
            "hs_task_body": initial_body,
            "hs_timestamp": (datetime.now(UTC) + timedelta(days=1)).isoformat(),
            "hubspot_owner_id": chosen,
            "hs_task_status": "NOT_STARTED",
            "hs_task_type": "TODO",
        },
        [
            {"to": {"id": state["company_id"]}, "types": [kinds["tasks->companies"]]},
            {"to": {"id": state["contact_id"]}, "types": [kinds["tasks->contacts"]]},
        ],
    )
    task = client.get("tasks", task_id, ["hs_task_body", "hs_task_status", "hubspot_owner_id"])
    if state["marker"] not in (task["properties"].get("hs_task_body") or ""):
        raise HubSpotError("Saved task marker is missing; refusing to overwrite another task.")
    final_body = (
        initial_body + "\nIntegration update verified. Task remains open for manual review."
    )
    client.update_task(task_id, final_body)
    verified = client.get("tasks", task_id, ["hs_task_body", "hs_task_status", "hubspot_owner_id"])
    props = verified["properties"]
    if (
        "Integration update verified" not in (props.get("hs_task_body") or "")
        or props.get("hs_task_status") != "NOT_STARTED"
        or str(props.get("hubspot_owner_id")) != chosen
    ):
        raise HubSpotError("Task readback did not confirm its body, status, and owner.")
    matches = client.tasks_by_marker(state["company_id"], state["marker"])
    if len(matches) != 1 or str(matches[0]["id"]) != task_id:
        raise HubSpotError("Association/marker readback is not yet conclusive; rerun to verify.")
    contact_links = client.pages(f"{client.objects}/tasks/{task_id}/associations/contacts")
    if state["contact_id"] not in {str(link["toObjectId"]) for link in contact_links}:
        raise HubSpotError("Task-to-contact association was not found on readback.")
    state["verified_at"] = datetime.now(UTC).isoformat()
    state["task_status"] = props["hs_task_status"]
    save_state(path, state)
    return state


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--list-owners", action="store_true", help="Read-only owner ID discovery")
    parser.add_argument("--owner-id")
    parser.add_argument("--state", type=Path, default=Path(".local/hubspot-spike.json"))
    args = parser.parse_args()
    settings = get_settings()
    try:
        if not settings.demo_mode:
            raise ValueError(
                "Integration checks require DEMO_MODE=true and a dedicated demo account."
            )
        with HubSpotClient(
            settings.hubspot_access_token.get_secret_value(), settings.hubspot_api_version
        ) as client:
            if args.list_owners:
                print(
                    json.dumps(
                        {
                            "active_owner_ids": [
                                str(o["id"])
                                for o in client.owners()
                                if not o.get("archived") and o.get("userId") is not None
                            ]
                        },
                        indent=2,
                    )
                )
            else:
                result = run_spike(client, args.state, args.owner_id)
                print(json.dumps(result, indent=2))
    except (ValueError, OSError, HubSpotError) as exc:
        print(f"HubSpot integration check failed: {exc}", file=sys.stderr)
        raise SystemExit(1) from None


if __name__ == "__main__":
    main()
