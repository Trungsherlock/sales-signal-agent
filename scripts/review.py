"""Post a saved recommendation to Slack, inspect reviews, or retry decision writeback."""

import argparse
import asyncio
import json
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.config import get_settings
from app.db import make_engine
from app.integrations.slack import SlackClient, SlackError
from app.models import Recommendation, Review
from app.services.reviews import post_recommendation, sync_review


async def run(args):
    settings = get_settings()
    engine = make_engine(settings)
    slack = SlackClient(settings.slack_bot_token.get_secret_value())
    try:
        if args.command == "list":
            with Session(engine) as session:
                rows = []
                for rec in session.scalars(
                    select(Recommendation).order_by(Recommendation.created_at)
                ):
                    reviews = list(
                        session.scalars(
                            select(Review).where(
                                Review.recommendation_id == rec.id,
                            )
                        )
                    )
                    rows.append(
                        {
                            "recommendation_id": str(rec.id),
                            "account_id": rec.account_id,
                            "review_state": rec.review_state,
                            "task_id": rec.hubspot_task_id,
                            "channel": rec.slack_channel_id,
                            "ts": rec.slack_message_ts,
                            "slack_delivery_error": rec.slack_delivery_error,
                            "reviews": [
                                {
                                    "review_id": str(r.id),
                                    "decision": r.decision,
                                    "hubspot_synced_at": r.hubspot_synced_at.isoformat()
                                    if r.hubspot_synced_at
                                    else None,
                                    "hubspot_error": r.hubspot_error,
                                    "slack_error": r.slack_error,
                                }
                                for r in reviews
                            ],
                        }
                    )
            print(json.dumps(rows, indent=2))
        elif args.command == "post":
            result = await post_recommendation(engine, args.recommendation, settings, slack)
            print(json.dumps(result, indent=2))
        else:
            await sync_review(engine, args.review, settings, slack)
            with Session(engine) as session:
                review = session.get(Review, args.review)
                print(
                    json.dumps(
                        {
                            "review_id": str(review.id),
                            "hubspot_synced": bool(review.hubspot_synced_at),
                            "hubspot_error": review.hubspot_error,
                            "slack_error": review.slack_error,
                        },
                        indent=2,
                    )
                )
                if not review.hubspot_synced_at or review.slack_error:
                    raise SystemExit(1)
    finally:
        await slack.close()
        engine.dispose()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("list")
    post = commands.add_parser("post")
    post.add_argument("--recommendation", required=True, type=UUID)
    retry = commands.add_parser("retry")
    retry.add_argument("--review", required=True, type=UUID)
    args = parser.parse_args()
    try:
        asyncio.run(run(args))
    except (ValueError, SlackError) as exc:
        parser.exit(1, f"Review command failed: {exc}\n")
    except SQLAlchemyError:
        parser.exit(1, "Review command failed; check PostgreSQL and apply migrations.\n")


if __name__ == "__main__":
    main()
