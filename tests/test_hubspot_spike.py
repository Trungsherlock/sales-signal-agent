import json

import httpx
import pytest

from app.integrations.hubspot import AmbiguousCreate, HubSpotClient, HubSpotError
from scripts.spike_hubspot import run_spike


class DemoHubSpot:
    """Stateful fake checks real request paths and records external effects."""

    def __init__(self):
        self.records = {"companies": {}, "contacts": {}, "tasks": {}}
        self.links = {}
        self.task_timeout = False
        self.creates = []
        self.association_ids = {
            ("contacts", "companies"): 1001,
            ("tasks", "companies"): 1002,
            ("tasks", "contacts"): 1003,
        }

    def handle(self, request):
        assert request.headers["authorization"] == "Bearer test-token"
        path = request.url.path
        if path == "/crm/owners/2026-09":
            return httpx.Response(200, json={"results": [{"id": "77", "userId": 88}]})
        if path.startswith("/crm/associations/2026-09/"):
            _, _, _, _, source, target, _ = path.split("/")
            return httpx.Response(
                200,
                json={
                    "results": [
                        {
                            "category": "HUBSPOT_DEFINED",
                            "label": None,
                            "typeId": self.association_ids[(source, target)],
                        }
                    ]
                },
            )
        assert path.startswith("/crm/objects/2026-09/")
        segments = path.removeprefix("/crm/objects/2026-09/").split("/")
        object_type = segments[0]
        if segments[-1] == "search":
            return httpx.Response(200, json={"results": []})
        if len(segments) == 1 and request.method == "POST":
            payload = json.loads(request.content)
            record_id = str(len(self.creates) + 1)
            self.creates.append(object_type)
            record = {"id": record_id, "properties": payload["properties"]}
            self.records[object_type][record_id] = record
            for association in payload["associations"]:
                type_id = association["types"][0]["associationTypeId"]
                target = next(
                    target
                    for (source, target), value in self.association_ids.items()
                    if value == type_id and source == object_type
                )
                target_id = association["to"]["id"]
                self.links[(object_type, record_id, target)] = [{"toObjectId": target_id}]
                self.links[(target, target_id, object_type)] = [{"toObjectId": record_id}]
            if object_type == "tasks" and self.task_timeout:
                raise httpx.ReadTimeout("Lost create response", request=request)
            return httpx.Response(201, json=record)
        record_id = segments[1]
        if "associations" in segments:
            target = segments[3]
            if request.method == "PUT":
                return httpx.Response(200, json={"fromObjectId": record_id})
            return httpx.Response(
                200, json={"results": self.links.get((object_type, record_id, target), [])}
            )
        record = self.records[object_type][record_id]
        if request.method == "PATCH":
            record["properties"].update(json.loads(request.content)["properties"])
        return httpx.Response(200, json=record)


def test_complete_spike_and_rerun_reuse_records(tmp_path):
    fake = DemoHubSpot()
    state_path = tmp_path / "state.json"
    with HubSpotClient(
        "test-token", "2026-09", transport=httpx.MockTransport(fake.handle)
    ) as client:
        first = run_spike(client, state_path, None)
        second = run_spike(client, state_path, None)
    assert first["task_id"] == second["task_id"]
    assert fake.creates == ["companies", "contacts", "tasks"]
    assert second["association_types"]["tasks->companies"]["associationTypeId"] == 1002
    assert second["task_status"] == "NOT_STARTED"


def test_lost_create_response_is_reconciled_without_second_task(tmp_path):
    fake = DemoHubSpot()
    fake.task_timeout = True
    path = tmp_path / "state.json"
    with HubSpotClient(
        "test-token", "2026-09", transport=httpx.MockTransport(fake.handle)
    ) as client:
        with pytest.raises(AmbiguousCreate):
            run_spike(client, path, None)
        assert json.loads(path.read_text())["pending_create"] == "task_id"
        fake.task_timeout = False
        result = run_spike(client, path, None)
    assert "verified_at" in result
    assert "pending_create" not in result
    assert fake.creates.count("tasks") == 1


def test_unresolved_create_not_found_is_not_blindly_retried(tmp_path):
    fake = DemoHubSpot()
    fake.task_timeout = True
    path = tmp_path / "state.json"
    with HubSpotClient(
        "test-token", "2026-09", transport=httpx.MockTransport(fake.handle)
    ) as client:
        with pytest.raises(AmbiguousCreate):
            run_spike(client, path, None)
        fake.links.clear()  # Simulate association reads that cannot establish whether it exists.
        with pytest.raises(HubSpotError, match="Unresolved create"):
            run_spike(client, path, None)
    assert fake.creates.count("tasks") == 1


def test_owner_pages_and_association_pages_follow_after_cursor():
    seen = []

    def handle(request):
        seen.append(request.url.params.get("after"))
        if "after" not in request.url.params:
            return httpx.Response(
                200, json={"results": [{"id": "1"}], "paging": {"next": {"after": "next-page"}}}
            )
        return httpx.Response(200, json={"results": [{"id": "2"}]})

    with HubSpotClient("test-token", "2026-09", transport=httpx.MockTransport(handle)) as client:
        assert [o["id"] for o in client.owners()] == ["1", "2"]
    assert seen == [None, "next-page"]


@pytest.mark.parametrize("status", [401, 403, 429, 503])
def test_error_does_not_expose_raw_response_or_token(status):
    def handle(request):
        return httpx.Response(status, json={"message": "test-token sensitive-contact-data"})

    with HubSpotClient("test-token", "2026-09", transport=httpx.MockTransport(handle)) as client:
        with pytest.raises(HubSpotError) as caught:
            client.owners()
    assert str(status) in str(caught.value)
    assert "test-token" not in str(caught.value)
    assert "sensitive-contact-data" not in str(caught.value)
