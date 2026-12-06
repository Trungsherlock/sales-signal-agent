"""Post one integration-check button to the configured demo channel (no sales action)."""

import argparse
import asyncio
import json
import sys
from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

from app.config import get_settings
from app.integrations.slack import SlackClient, SlackError
from scripts.spike_hubspot import save_state


async def run_spike(state_path: Path, check_only: bool):
    settings = get_settings()
    required = {
        "SLACK_BOT_TOKEN": settings.slack_bot_token.get_secret_value(),
        "SLACK_SIGNING_SECRET": settings.slack_signing_secret.get_secret_value(),
        "SLACK_CHANNEL_ID": settings.slack_channel_id,
        "SLACK_TEAM_ID": settings.slack_team_id,
        "SLACK_REVIEWER_IDS": settings.reviewer_ids,
    }
    missing = [key for key, value in required.items() if not value]
    if missing:
        raise ValueError("Set these values in .env: " + ", ".join(missing))
    if not settings.demo_mode:
        raise ValueError("Integration checks require DEMO_MODE=true.")
    client = SlackClient(settings.slack_bot_token.get_secret_value())
    try:
        auth = await client.auth_test()
        if auth.get("team_id") != settings.slack_team_id:
            raise ValueError("SLACK_TEAM_ID does not match the bot token's workspace.")
        if check_only:
            print("Slack authentication and workspace match verified; no message posted.")
            return
        if state_path.exists():
            raise ValueError(
                "A Slack spike was already attempted. Reuse its button; inspect the saved state "
                "and channel before selecting a different --state path for another message."
            )
        state = {
            "run_id": f"SSA-SETUP-{uuid4().hex}",
            "channel": settings.slack_channel_id,
            "post_status": "attempting",
        }
        save_state(state_path, state)
        result = await client.post_spike(settings.slack_channel_id, state["run_id"])
        state.update(
            {
                "post_status": "posted",
                "channel": result["channel"],
                "ts": result["ts"],
                "posted_at": datetime.now(UTC).isoformat(),
            }
        )
        save_state(state_path, state)
        print(json.dumps(state, indent=2))
        print("Click Open test modal in Slack, then Confirm. Check API logs for the same run ID.")
    finally:
        await client.close()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true", help="Authenticate without posting")
    parser.add_argument("--state", type=Path, default=Path(".local/slack-spike.json"))
    args = parser.parse_args()
    try:
        asyncio.run(run_spike(args.state, args.check))
    except (ValueError, OSError, SlackError) as exc:
        print(f"Slack integration check failed: {exc}", file=sys.stderr)
        raise SystemExit(1) from None


if __name__ == "__main__":
    main()
