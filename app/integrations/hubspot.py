"""HubSpot M1 client. Creates are never retried automatically."""

import re

import httpx


class HubSpotError(RuntimeError):
    pass


class AmbiguousCreate(HubSpotError):
    """A create may have succeeded; reconcile before trying it again."""


class HubSpotClient:
    def __init__(self, token: str, version: str, *, transport: httpx.BaseTransport | None = None):
        if not token:
            raise ValueError("Set HUBSPOT_ACCESS_TOKEN in .env.")
        if not re.fullmatch(r"\d{4}-(03|09)", version):
            raise ValueError("Set HUBSPOT_API_VERSION to a supported date version, e.g. 2026-09.")
        self.version = version
        self.objects = f"/crm/objects/{version}"
        self.http = httpx.Client(
            base_url="https://api.hubapi.com",
            headers={"Authorization": f"Bearer {token}"},
            timeout=10,
            transport=transport,
        )

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.http.close()

    def request(self, method: str, path: str, *, create: bool = False, **kwargs) -> dict:
        try:
            response = self.http.request(method, path, **kwargs)
        except httpx.TransportError:
            if create:
                raise AmbiguousCreate(
                    "HubSpot create response unavailable. Inspect the demo records before retrying."
                ) from None
            raise HubSpotError("HubSpot connection failed; no automatic retry performed.") from None
        if response.status_code >= 500 and create:
            raise AmbiguousCreate("HubSpot create returned 5xx; reconcile before retrying.")
        if response.is_error:
            # Never surface raw responses, authorization headers, or contact data.
            retry = " Honor Retry-After before retrying." if response.status_code == 429 else ""
            raise HubSpotError(f"HubSpot HTTP {response.status_code} for {method} {path}.{retry}")
        try:
            data = response.json()
            if not isinstance(data, dict):
                raise ValueError
            return data
        except ValueError:
            error = AmbiguousCreate if create else HubSpotError
            raise error(
                "HubSpot returned an invalid response; inspect records before retrying."
            ) from None

    def pages(self, path: str, **params) -> list[dict]:
        results = []
        seen = set()
        while True:
            data = self.request("GET", path, params={"limit": 100, **params})
            results.extend(data["results"])
            after = data.get("paging", {}).get("next", {}).get("after")
            if after is None:
                return results
            if str(after) in seen:
                raise HubSpotError("HubSpot returned a repeated pagination cursor.")
            seen.add(str(after))
            params["after"] = after

    def owners(self) -> list[dict]:
        return self.pages(f"/crm/owners/{self.version}", archived="false")

    def association_type(self, source: str, target: str) -> dict:
        data = self.request("GET", f"/crm/associations/{self.version}/{source}/{target}/labels")
        matches = [
            item
            for item in data["results"]
            if item.get("category") == "HUBSPOT_DEFINED" and item.get("label") is None
        ]
        if len(matches) != 1:
            raise HubSpotError(f"Expected one default association for {source} -> {target}.")
        return {
            "associationCategory": matches[0]["category"],
            "associationTypeId": matches[0]["typeId"],
        }

    def find(self, object_type: str, property_name: str, value: str) -> dict | None:
        data = self.request(
            "POST",
            f"{self.objects}/{object_type}/search",
            json={
                "filterGroups": [
                    {"filters": [{"propertyName": property_name, "operator": "EQ", "value": value}]}
                ],
                "properties": [property_name],
                "limit": 2,
            },
        )
        if len(data["results"]) > 1:
            raise HubSpotError(f"Multiple matching demo {object_type}; inspect before proceeding.")
        return next(iter(data["results"]), None)

    def create(self, object_type: str, properties: dict, associations: list | None = None) -> dict:
        return self.request(
            "POST",
            f"{self.objects}/{object_type}",
            create=True,
            json={"properties": properties, "associations": associations or []},
        )

    def get(self, object_type: str, record_id: str, properties: list[str]) -> dict:
        return self.request(
            "GET",
            f"{self.objects}/{object_type}/{record_id}",
            params={"properties": ",".join(properties)},
        )

    def associate(self, source: str, source_id: str, target: str, target_id: str, kind: dict):
        self.request(
            "PUT",
            (f"{self.objects}/{source}/{source_id}/associations/{target}/{target_id}"),
            json=[kind],
        )

    def update_task(self, task_id: str, body: str) -> dict:
        return self.request(
            "PATCH", f"{self.objects}/tasks/{task_id}", json={"properties": {"hs_task_body": body}}
        )

    def tasks_by_marker(self, company_id: str, marker: str) -> list[dict]:
        # Enumerate associated tasks without relying on search indexing or HTML tokenization.
        links = self.pages(f"{self.objects}/companies/{company_id}/associations/tasks")
        tasks = [
            self.get(
                "tasks",
                str(link["toObjectId"]),
                ["hs_task_body", "hs_task_status", "hs_task_subject", "hubspot_owner_id"],
            )
            for link in links
        ]
        return [task for task in tasks if marker in (task["properties"].get("hs_task_body") or "")]
