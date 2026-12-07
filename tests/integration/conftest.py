"""A real, throw-away PostgreSQL for integration tests (Docker required).

One container per test session, migrated with Alembic exactly like production;
tables are emptied between tests.
"""

from collections.abc import Iterator
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import Engine, text
from testcontainers.community.postgres import PostgresContainer

from netops.bootstrap import Database
from netops.infrastructure.db.engine import make_engine, make_session_factory

# Same major version as docker-compose.yml and production.
POSTGRES_IMAGE = "postgres:17-alpine"
ROOT = Path(__file__).parents[2]


def alembic_config(engine: Engine) -> Config:
    config = Config(str(ROOT / "alembic.ini"))
    config.attributes["engine"] = engine
    return config


def migrate(engine: Engine, revision: str = "head", *, down: bool = False) -> None:
    config = alembic_config(engine)
    with engine.begin() as connection:
        config.attributes["connection"] = connection
        if down:
            command.downgrade(config, revision)
        else:
            command.upgrade(config, revision)


@pytest.fixture(scope="session")
def postgres() -> Iterator[PostgresContainer]:
    with PostgresContainer(
        POSTGRES_IMAGE, username="netops", password="netops-test", dbname="netops", driver="psycopg"
    ) as container:
        yield container


@pytest.fixture(scope="session")
def engine(postgres: PostgresContainer) -> Iterator[Engine]:
    engine = make_engine(postgres.get_connection_url())
    migrate(engine)
    yield engine
    engine.dispose()


@pytest.fixture
def db(engine: Engine) -> Iterator[Database]:
    yield Database(engine=engine, sessions=make_session_factory(engine))
    with engine.begin() as connection:
        connection.execute(text("TRUNCATE change_requests, api_keys CASCADE"))


def pytest_collection_modifyitems(items: list[pytest.Item]) -> None:
    for item in items:
        if Path(__file__).parent in item.path.parents:
            item.add_marker(pytest.mark.integration)
