"""Alembic environment: run migrations against the database from the settings."""

from alembic import context
from sqlalchemy import Connection

from netops.infrastructure.config import DatabaseSettings
from netops.infrastructure.db.engine import make_engine
from netops.infrastructure.db.models import Base

target_metadata = Base.metadata


def run(connection: Connection) -> None:
    context.configure(connection=connection, target_metadata=target_metadata, compare_type=True)
    with context.begin_transaction():
        context.run_migrations()


# A caller (e.g. a test) may pass its own connection; otherwise use the settings.
existing = context.config.attributes.get("connection")
if existing is not None:
    run(existing)
else:
    with make_engine(DatabaseSettings().url).connect() as connection:  # type: ignore[call-arg]
        run(connection)
