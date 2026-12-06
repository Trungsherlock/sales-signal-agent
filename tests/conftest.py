from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy.orm import Session

from app.config import get_settings
from app.db import make_engine
from scripts.setup_test_db import test_database_url as validated_test_url

ROOT = Path(__file__).resolve().parents[1]


def migration_config(connection):
    config = Config(str(ROOT / "alembic.ini"))
    config.attributes["connection"] = connection
    return config


@pytest.fixture(scope="session")
def db_engine():
    settings = get_settings()
    validated_test_url(settings)
    engine = make_engine(settings.model_copy(update={"database_url": settings.database_url_test}))
    try:
        with engine.begin() as connection:
            command.upgrade(migration_config(connection), "head")
        yield engine
    finally:
        engine.dispose()


@pytest.fixture
def db_connection(db_engine):
    with db_engine.connect() as connection:
        transaction = connection.begin()
        try:
            yield connection
        finally:
            transaction.rollback()


@pytest.fixture
def db_session(db_connection):
    with Session(bind=db_connection, join_transaction_mode="create_savepoint") as session:
        yield session
