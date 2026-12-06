"""Evaluate account signals and CRM context; polling performs readiness checks."""

import argparse
import json
import logging
import signal
from contextlib import ExitStack
from datetime import UTC, datetime
from threading import Event

from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.config import get_settings
from app.db import check_database, make_engine
from app.integrations.hubspot import HubSpotClient
from app.integrations.llm import LLMClient
from app.models import Account, Recommendation, SignalRun
from app.models import Event as ProductEvent
from app.services.facts import iso, utc
from app.services.gates import evaluate_account
from app.services.recommendations import generate_recommendation
from app.services.signals import load_config

logger = logging.getLogger(__name__)


def row_dict(record):
    return {column.name: getattr(record, column.name) for column in record.__table__.columns}


def run_once(engine, as_of, client=None, account_id=None, llm=None):
    if llm and not client:
        raise ValueError("HubSpot must be configured before generating recommendations.")
    catalog, policy = load_config()
    with Session(engine) as session:
        query = select(Account).order_by(Account.id)
        if account_id:
            query = query.where(Account.id == account_id)
        accounts = [row_dict(account) for account in session.scalars(query)]
        work = [
            (
                account,
                [
                    row_dict(event)
                    for event in session.scalars(
                        select(ProductEvent).where(ProductEvent.account_id == account["id"])
                    )
                ],
                [
                    row_dict(rec)
                    for rec in session.scalars(
                        select(Recommendation).where(Recommendation.account_id == account["id"])
                    )
                ],
            )
            for account in accounts
        ]
    if account_id and not work:
        raise ValueError("Unknown account; run scripts.seed_demo first.")
    results = []
    for account, events, history in work:
        # Avoid CRM reads when local history or the absence of signals already blocks delivery.
        preliminary = evaluate_account(account, events, None, as_of, catalog, policy, history)
        snapshot = None
        if preliminary["state"] == "needs_context" and client:
            snapshot = client.fetch_context(
                account,
                iso(datetime.now(UTC)),
                task_ids=[
                    item["hubspot_task_id"] for item in history if item.get("hubspot_task_id")
                ],
            )
        result = evaluate_account(account, events, snapshot, as_of, catalog, policy, history)
        run = SignalRun(
            account_id=account["id"],
            as_of=as_of,
            rule_version=policy["rule_version"],
            facts={
                **result["facts"],
                "decision": {
                    key: result[key]
                    for key in ("state", "reason", "missing_context", "existing_task_id")
                },
            },
            candidate_reasons=result["candidate_reasons"],
            gate_result="pass" if result["state"] == "candidate" else result["state"],
            crm_snapshot=snapshot,
            context_fetched_at=utc(snapshot["fetched_at"]) if snapshot else None,
        )
        with Session(engine) as session, session.begin():
            session.add(run)
            session.flush()
            result["signal_run_id"] = str(run.id)
        if result["state"] == "candidate" and llm:
            result.update(
                generate_recommendation(engine, result, account, events, catalog, llm, client)
            )
        results.append(result)
    return results


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--once", action="store_true")
    mode.add_argument("--poll", action="store_true")
    parser.add_argument(
        "--as-of", help="Explicit event-time timestamp for reproducible demo replay"
    )
    parser.add_argument("--account", help="Evaluate only this local account ID")
    parser.add_argument(
        "--generate",
        action="store_true",
        help="Assess candidates with the configured LLM and create a HubSpot review task",
    )
    args = parser.parse_args()
    if args.generate and not args.once:
        parser.error("--generate requires --once")
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    logging.getLogger("httpx").setLevel(logging.WARNING)
    settings = get_settings()
    engine = make_engine(settings)
    if args.once:
        try:
            as_of = utc(args.as_of) if args.as_of else datetime.now(UTC)
            with ExitStack() as stack:
                client = None
                if (
                    settings.hubspot_access_token.get_secret_value()
                    and settings.hubspot_api_version
                ):
                    client = stack.enter_context(
                        HubSpotClient(
                            settings.hubspot_access_token.get_secret_value(),
                            settings.hubspot_api_version,
                        )
                    )
                llm = (
                    stack.enter_context(
                        LLMClient(
                            settings.llm_api_key.get_secret_value(),
                            settings.llm_model,
                            provider=settings.llm_provider,
                            effort=settings.llm_effort,
                        )
                    )
                    if args.generate
                    else None
                )
                results = run_once(engine, as_of, client, args.account, llm)
            print(json.dumps(results, indent=2))
        except ValueError as exc:
            logger.error("Evaluation failed: %s", exc)
            raise SystemExit(1) from None
        except SQLAlchemyError:
            logger.error("Evaluation failed; check PostgreSQL and migrations.")
            raise SystemExit(1) from None
        finally:
            engine.dispose()
        return
    stopped = Event()
    for signum in (signal.SIGINT, signal.SIGTERM):
        signal.signal(signum, lambda *_: stopped.set())
    try:
        while not stopped.is_set():
            try:
                check_database(engine)
                logger.info("Database ready; use --once for account evaluation. Polling is idle.")
            except SQLAlchemyError:
                # Do not log connection strings or credentials.
                logger.error("Database readiness check failed.")
            stopped.wait(settings.worker_poll_seconds)
    finally:
        engine.dispose()


if __name__ == "__main__":
    main()
