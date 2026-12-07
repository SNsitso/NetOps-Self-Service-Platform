"""PostgreSQL adapter for the ChangeRequestRepository port."""

from __future__ import annotations

from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from netops.application.ports import Page
from netops.domain.change_request.change_request import ChangeRequest
from netops.domain.change_request.status import ChangeRequestStatus
from netops.domain.change_request.target import ChangeTarget
from netops.infrastructure.db.mappers import resource_key_to_text, to_domain, to_row, update_row
from netops.infrastructure.db.models import ACTIVE_STATUSES, ChangeRequestRow


class SqlChangeRequestRepository:
    def __init__(self, session: Session) -> None:
        self._session = session
        # Rows loaded in this unit of work: `save` updates them, so the version check
        # (optimistic locking) compares with the version that was read.
        self._rows: dict[UUID, ChangeRequestRow] = {}

    def add(self, change_request: ChangeRequest) -> None:
        row = to_row(change_request)
        self._session.add(row)
        self._rows[change_request.id] = row

    def get(self, change_request_id: UUID) -> ChangeRequest | None:
        row = self._session.get(ChangeRequestRow, change_request_id)
        if row is None:
            return None
        self._rows[change_request_id] = row
        return to_domain(row)

    def save(self, change_request: ChangeRequest) -> None:
        row = self._rows.get(change_request.id)
        if row is None:
            raise ValueError(f"change request {change_request.id} was not loaded in this unit")
        update_row(row, change_request)

    def search(
        self,
        *,
        status: ChangeRequestStatus | None,
        kind: str | None,
        limit: int,
        offset: int,
        requester: str | None = None,
    ) -> Page:
        query = select(ChangeRequestRow)
        if requester is not None:
            query = query.where(ChangeRequestRow.requester == requester)
        if status is not None:
            query = query.where(ChangeRequestRow.status == status.value)
        if kind is not None:
            query = query.where(ChangeRequestRow.kind == kind)
        total = self._session.scalar(select(func.count()).select_from(query.subquery())) or 0
        rows = self._session.scalars(
            query.order_by(ChangeRequestRow.created_at.desc(), ChangeRequestRow.id)
            .limit(limit)
            .offset(offset)
        )
        return Page(items=tuple(to_domain(row) for row in rows), total=total)

    def find_active_for(self, target: ChangeTarget) -> list[ChangeRequest]:
        rows = self._session.scalars(
            select(ChangeRequestRow).where(
                ChangeRequestRow.kind == target.KIND,
                ChangeRequestRow.resource_key == resource_key_to_text(target),
                ChangeRequestRow.status.in_(ACTIVE_STATUSES),
            )
        )
        return [to_domain(row) for row in rows]
