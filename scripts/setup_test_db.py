"""Create the dedicated PostgreSQL test database without deleting existing data."""

import sys

import psycopg
from psycopg import sql
from sqlalchemy.engine import make_url

from app.config import Settings, get_settings


def test_database_url(settings: Settings):
    target = make_url(settings.database_url_test.get_secret_value())
    application = make_url(settings.database_url.get_secret_value())
    if target.get_backend_name() != "postgresql":
        raise ValueError("DATABASE_URL_TEST must point to PostgreSQL.")
    if not target.database or not target.database.endswith("_test"):
        raise ValueError("The test database name must end in _test.")
    if target.database == application.database:
        raise ValueError("The test database name must differ from the application database name.")
    return target


def main():
    try:
        target = test_database_url(get_settings())
        with psycopg.connect(
            host=target.host,
            port=target.port or 5432,
            user=target.username,
            password=target.password,
            dbname="postgres",
            autocommit=True,
            connect_timeout=3,
        ) as connection:
            exists = connection.execute(
                "SELECT 1 FROM pg_database WHERE datname = %s", (target.database,)
            ).fetchone()
            if not exists:
                connection.execute(
                    sql.SQL("CREATE DATABASE {}").format(sql.Identifier(target.database))
                )
        print(
            "Dedicated test database is ready. Pytest applies its migrations before database tests."
        )
    except ValueError as exc:
        print(str(exc), file=sys.stderr)
        raise SystemExit(1) from None
    except psycopg.Error:
        print(
            "Could not prepare the test database; check PostgreSQL and DATABASE_URL_TEST.",
            file=sys.stderr,
        )
        raise SystemExit(1) from None


if __name__ == "__main__":
    main()
