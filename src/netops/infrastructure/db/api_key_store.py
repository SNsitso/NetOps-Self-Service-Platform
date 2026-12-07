"""PostgreSQL adapter for the ApiKeyStore port. Each call is its own short transaction."""

from __future__ import annotations

from datetime import datetime

from sqlalchemy import select, update
from sqlalchemy.orm import Session, sessionmaker

from netops.application.api_keys import ApiKeyRecord
from netops.application.identity import Role
from netops.infrastructure.db.models import ApiKeyRow


def _to_record(row: ApiKeyRow) -> ApiKeyRecord:
    return ApiKeyRecord(
        key_id=row.key_id,
        secret_hash=row.secret_hash,
        owner=row.owner,
        roles=frozenset(Role(r) for r in row.roles),
        created_at=row.created_at,
        revoked_at=row.revoked_at,
    )


class SqlApiKeyStore:
    def __init__(self, session_factory: sessionmaker[Session]) -> None:
        self._session_factory = session_factory

    def add(self, record: ApiKeyRecord) -> None:
        with self._session_factory.begin() as session:
            session.add(
                ApiKeyRow(
                    key_id=record.key_id,
                    secret_hash=record.secret_hash,
                    owner=record.owner,
                    roles=sorted(r.value for r in record.roles),
                    created_at=record.created_at,
                    revoked_at=record.revoked_at,
                )
            )

    def find(self, key_id: str) -> ApiKeyRecord | None:
        with self._session_factory() as session:
            row = session.get(ApiKeyRow, key_id)
            return _to_record(row) if row else None

    def revoke(self, key_id: str, *, at: datetime) -> bool:
        with self._session_factory.begin() as session:
            result = session.execute(
                update(ApiKeyRow)
                .where(ApiKeyRow.key_id == key_id, ApiKeyRow.revoked_at.is_(None))
                .values(revoked_at=at)
            )
            if result.rowcount:  # type: ignore[attr-defined]
                return True
            return session.get(ApiKeyRow, key_id) is not None  # already revoked: idempotent

    def all(self) -> list[ApiKeyRecord]:
        with self._session_factory() as session:
            return [_to_record(row) for row in session.scalars(select(ApiKeyRow))]
