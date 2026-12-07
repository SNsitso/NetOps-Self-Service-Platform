"""SQLAlchemy adapter for the UnitOfWork port: one session, one transaction."""

from __future__ import annotations

from types import TracebackType
from typing import Self

from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.orm.exc import StaleDataError

from netops.application.errors import ConflictError
from netops.infrastructure.db.models import ACTIVE_RESOURCE_INDEX
from netops.infrastructure.db.repository import SqlChangeRequestRepository


class SqlUnitOfWork:
    def __init__(self, session_factory: sessionmaker[Session]) -> None:
        self._session_factory = session_factory

    def __enter__(self) -> Self:
        self._session = self._session_factory()
        self._repository = SqlChangeRequestRepository(self._session)
        return self

    @property
    def change_requests(self) -> SqlChangeRequestRepository:
        return self._repository

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        self._session.rollback()  # no-op after a successful commit
        self._session.close()

    def commit(self) -> None:
        try:
            self._session.commit()
        except StaleDataError as exc:
            raise ConflictError(
                "the change request was modified by someone else, reload it and retry"
            ) from exc
        except IntegrityError as exc:
            if ACTIVE_RESOURCE_INDEX in str(exc.orig):
                raise ConflictError(
                    "another live change request targets the same resource"
                ) from exc
            raise
