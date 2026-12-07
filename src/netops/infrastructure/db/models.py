"""Database tables. Persistence concerns only: the business rules live in the domain."""

from __future__ import annotations

from datetime import datetime
from typing import Any
from uuid import UUID

from sqlalchemy import (
    BigInteger,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    MetaData,
    String,
    Text,
    UniqueConstraint,
    text,
)
from sqlalchemy.dialects.postgresql import ARRAY, JSONB
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship

from netops.domain.change_request.status import ChangeRequestStatus

# Predictable constraint names, so Alembic migrations can refer to them.
NAMING_CONVENTION = {
    "ix": "ix_%(table_name)s_%(column_0_name)s",
    "uq": "uq_%(table_name)s_%(column_0_name)s",
    "ck": "ck_%(table_name)s_%(constraint_name)s",
    "fk": "fk_%(table_name)s_%(column_0_name)s_%(referred_table_name)s",
    "pk": "pk_%(table_name)s",
}

ACTIVE_STATUSES = tuple(s.value for s in ChangeRequestStatus if not s.is_terminal)
ACTIVE_RESOURCE_INDEX = "uq_change_requests_active_resource"


class Base(DeclarativeBase):
    metadata = MetaData(naming_convention=NAMING_CONVENTION)


class StatusChangeRow(Base):
    """Append-only audit trail: one row per status change."""

    __tablename__ = "change_request_history"
    __table_args__ = (UniqueConstraint("change_request_id", "position"),)

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    change_request_id: Mapped[UUID] = mapped_column(
        ForeignKey("change_requests.id", ondelete="CASCADE"), index=True
    )
    position: Mapped[int] = mapped_column(Integer)
    from_status: Mapped[str | None] = mapped_column(String(32))
    to_status: Mapped[str] = mapped_column(String(32))
    at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    actor: Mapped[str] = mapped_column(String(255))
    reason: Mapped[str | None] = mapped_column(Text)


class ChangeRequestRow(Base):
    __tablename__ = "change_requests"
    __table_args__ = (
        # Database-level guarantee behind CHG-001: two concurrent submissions on the same
        # resource cannot both be live, even if both passed the policy check.
        Index(
            ACTIVE_RESOURCE_INDEX,
            "kind",
            "resource_key",
            unique=True,
            postgresql_where=text(f"status IN ({', '.join(repr(s) for s in ACTIVE_STATUSES)})"),
        ),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True)
    kind: Mapped[str] = mapped_column(String(32), index=True)
    action: Mapped[str] = mapped_column(String(16))
    target: Mapped[dict[str, Any]] = mapped_column(JSONB)
    resource_key: Mapped[str] = mapped_column(String(512))
    justification: Mapped[str] = mapped_column(Text)
    status: Mapped[str] = mapped_column(String(32), index=True)
    requester: Mapped[str] = mapped_column(String(255))
    approver: Mapped[str | None] = mapped_column(String(255))
    violations: Mapped[list[dict[str, str]]] = mapped_column(JSONB)
    plan: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    # Optimistic locking: every UPDATE checks and bumps the version.
    version: Mapped[int] = mapped_column(Integer)

    history: Mapped[list[StatusChangeRow]] = relationship(
        order_by=StatusChangeRow.position,
        cascade="all, delete-orphan",
        lazy="selectin",
    )

    __mapper_args__ = {"version_id_col": version}


class ApiKeyRow(Base):
    """Personal API keys. Only a SHA-256 digest of the secret is stored, never the secret."""

    __tablename__ = "api_keys"

    key_id: Mapped[str] = mapped_column(String(12), primary_key=True)
    secret_hash: Mapped[str] = mapped_column(String(64))
    owner: Mapped[str] = mapped_column(String(255), index=True)
    roles: Mapped[list[str]] = mapped_column(ARRAY(String(16)))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
