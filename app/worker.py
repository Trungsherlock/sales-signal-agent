"""M0 worker shell; signal processing and persisted jobs arrive in later milestones."""

import argparse
import logging
import signal
from threading import Event

from sqlalchemy.exc import SQLAlchemyError

from app.config import get_settings
from app.db import check_database, make_engine

logger = logging.getLogger(__name__)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--once", action="store_true")
    mode.add_argument("--poll", action="store_true")
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    settings = get_settings()
    engine = make_engine(settings)
    stopped = Event()
    for signum in (signal.SIGINT, signal.SIGTERM):
        signal.signal(signum, lambda *_: stopped.set())
    try:
        while not stopped.is_set():
            try:
                check_database(engine)
                logger.info("Database ready; M0 worker has no processing jobs configured.")
            except SQLAlchemyError:
                # Do not log connection strings or credentials.
                logger.error("Database readiness check failed.")
                if args.once:
                    raise SystemExit(1) from None
            if args.once:
                break
            stopped.wait(settings.worker_poll_seconds)
    finally:
        engine.dispose()


if __name__ == "__main__":
    main()
