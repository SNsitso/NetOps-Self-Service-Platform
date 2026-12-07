"""Alembic migrations against a real PostgreSQL."""

from alembic.autogenerate import compare_metadata
from alembic.migration import MigrationContext
from sqlalchemy import Engine, inspect, text

from netops.infrastructure.db.models import ACTIVE_STATUSES, Base
from tests.integration.conftest import migrate


def test_migrations_match_the_models(engine: Engine) -> None:
    """The equivalent of `alembic check`: a model changed without a migration fails here."""
    with engine.connect() as connection:
        diff = compare_metadata(MigrationContext.configure(connection), Base.metadata)
    assert diff == []


def test_migrations_can_be_rolled_back_and_replayed(engine: Engine) -> None:
    migrate(engine, "base", down=True)
    assert set(inspect(engine).get_table_names()) == {"alembic_version"}

    migrate(engine)
    assert {"change_requests", "change_request_history", "api_keys"} <= set(
        inspect(engine).get_table_names()
    )


def test_the_live_resource_index_covers_exactly_the_active_statuses(engine: Engine) -> None:
    with engine.connect() as connection:
        definition = connection.scalar(
            text(
                "SELECT indexdef FROM pg_indexes "
                "WHERE indexname = 'uq_change_requests_active_resource'"
            )
        )
    assert definition is not None and "UNIQUE" in definition
    for status in ACTIVE_STATUSES:
        assert f"'{status}'" in definition
    assert "'completed'" not in definition
