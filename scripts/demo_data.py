"""Fixed fictional inputs shared by the local demo commands."""

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

DEMO_IDENTITY = json.loads(
    (Path(__file__).resolve().parents[1] / "config/demo_identity.json").read_text(encoding="utf-8")
)

AS_OF = datetime(2026, 12, 6, 18, tzinfo=UTC)
BASELINE_AT = datetime(2026, 12, 1, tzinfo=UTC)
DEMO_ACCOUNTS = (
    {"id": "acct_northstar", "name": "Northstar Studio"},
    {"id": "acct_northstar_existing_task", "name": "Northstar Studio (existing task)"},
)


def iso(value: datetime) -> str:
    return value.isoformat().replace("+00:00", "Z")


def demo_events() -> list[dict]:
    events = []
    for account in DEMO_ACCOUNTS:
        account_id = account["id"]
        entries = [
            ("teammate_invited", {"invite_id": f"{account_id}_invite_{n}"}, 96 - n)
            for n in range(3)
        ] + [
            ("plan_limit_hit", {"feature": "exports", "limit": 10, "period": "calendar_month"}, 72),
            ("plan_limit_hit", {"feature": "exports", "limit": 10, "period": "calendar_month"}, 48),
            ("feature_used", {"feature": "exports"}, 47),
        ]
        for index, (kind, properties, hours_ago) in enumerate(entries):
            events.append(
                {
                    "event_id": f"{DEMO_IDENTITY['event_id_prefix']}_{account_id}_{index:02d}",
                    "account_id": account_id,
                    "user_id": f"{account_id}_user_1",
                    "event_type": kind,
                    "occurred_at": iso(AS_OF - timedelta(hours=hours_ago)),
                    "properties": properties,
                }
            )
    return events
