"""Replay the fixed demo events plus one deliberate duplicate through the API."""

import argparse
import sys

import httpx

from app.config import get_settings
from scripts.demo_data import AS_OF, demo_events, iso


def replay(client, key: str) -> dict:
    if not key:
        raise ValueError("Set INGEST_API_KEY in .env.")
    events = demo_events()
    counts = {"accepted": 0, "duplicate": 0}
    for event in [*events, events[0]]:
        response = client.post("/v1/events", json=event, headers={"X-API-Key": key})
        if response.status_code not in (200, 201):
            raise ValueError(
                f"Replay stopped at {event['event_id']}: HTTP {response.status_code}. "
                "Run seed_demo first and check the ingestion key."
            )
        status = response.json().get("status")
        expected = "accepted" if response.status_code == 201 else "duplicate"
        if status != expected:
            raise ValueError("API returned an unexpected event receipt.")
        counts[status] += 1
    return {
        "as_of": iso(AS_OF),
        "unique_events": len(events),
        "requests": len(events) + 1,
        **counts,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base-url", default="http://localhost:8000")
    args = parser.parse_args()
    settings = get_settings()
    try:
        if not settings.demo_mode:
            raise ValueError("Demo replay requires DEMO_MODE=true.")
        with httpx.Client(base_url=args.base_url, timeout=10) as client:
            print(replay(client, settings.ingest_api_key.get_secret_value()))
    except (ValueError, httpx.TransportError) as exc:
        message = str(exc) if isinstance(exc, ValueError) else "API connection failed."
        print(f"Demo replay failed: {message}", file=sys.stderr)
        raise SystemExit(1) from None


if __name__ == "__main__":
    main()
