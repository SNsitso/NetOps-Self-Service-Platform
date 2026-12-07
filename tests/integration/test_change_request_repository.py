"""The PostgreSQL repository and unit of work, including concurrency guarantees."""

from datetime import timedelta
from uuid import uuid4

import pytest
from sqlalchemy.exc import IntegrityError

from netops.application.errors import ConflictError
from netops.bootstrap import Database
from netops.domain.change_request.change_request import ChangeRequest
from netops.domain.change_request.policy import ChangePolicy
from netops.domain.change_request.status import ChangeRequestStatus
from netops.domain.change_request.target import ChangeAction, ChangeTarget
from netops.domain.dns.record import DnsRecord, DnsRecordType
from netops.domain.firewall.rule import Direction, FirewallRule
from netops.domain.load_balancer.backend import LbBackend
from netops.domain.shared.network import Cidr, PortRange, Protocol
from netops.infrastructure.db.unit_of_work import SqlUnitOfWork
from tests.fakes import PLAN, T0

S = ChangeRequestStatus
RULE = FirewallRule(
    security_group="payments-api",
    direction=Direction.INGRESS,
    protocol=Protocol.TCP,
    ports=PortRange.single(443),
    peer=Cidr.parse("10.20.0.0/16"),
)
RECORD = DnsRecord(
    zone="internal.example.com", name="billing", type=DnsRecordType.A, value="10.0.0.1"
)


def new_request(target: ChangeTarget = RULE, minutes: int = 0) -> ChangeRequest:
    at = T0 + timedelta(minutes=minutes)
    cr = ChangeRequest.submit(
        id=uuid4(),
        requester="alice",
        action=ChangeAction.CREATE,
        target=target,
        justification="Integration test change",
        at=at,
    )
    ChangePolicy().screen(cr, pending=[], at=at)
    return cr


def store(db: Database, *requests: ChangeRequest) -> None:
    with SqlUnitOfWork(db.sessions) as uow:
        for cr in requests:
            uow.change_requests.add(cr)
        uow.commit()


def test_a_change_request_is_stored_and_loaded_unchanged(db: Database) -> None:
    cr = new_request(LbBackend.of("billing-tg", "fd00::10", 8080))
    store(db, cr)

    with SqlUnitOfWork(db.sessions) as uow:
        loaded = uow.change_requests.get(cr.id)

    assert loaded is not None
    assert (loaded.target, loaded.status, loaded.history, loaded.created_at) == (
        cr.target,
        cr.status,
        cr.history,
        cr.created_at,
    )


def test_unknown_id(db: Database) -> None:
    with SqlUnitOfWork(db.sessions) as uow:
        assert uow.change_requests.get(uuid4()) is None


def test_saving_appends_to_the_history(db: Database) -> None:
    cr = new_request()
    store(db, cr)

    with SqlUnitOfWork(db.sessions) as uow:
        loaded = uow.change_requests.get(cr.id)
        assert loaded is not None
        loaded.mark_planned(plan=PLAN, at=T0)
        loaded.approve("bob", at=T0, comment="ok")
        uow.change_requests.save(loaded)
        uow.commit()

    with SqlUnitOfWork(db.sessions) as uow:
        reloaded = uow.change_requests.get(cr.id)
    assert reloaded is not None
    assert [h.to_status for h in reloaded.history] == [
        S.SUBMITTED,
        S.VALIDATED,
        S.PLANNED,
        S.APPROVED,
    ]
    assert (reloaded.approver, reloaded.history[-1].reason) == ("bob", "ok")


def test_nothing_is_written_without_commit(db: Database) -> None:
    cr = new_request()
    with SqlUnitOfWork(db.sessions) as uow:
        uow.change_requests.add(cr)  # no commit

    with SqlUnitOfWork(db.sessions) as uow:
        assert uow.change_requests.get(cr.id) is None


def test_save_requires_a_loaded_change_request(db: Database) -> None:
    with SqlUnitOfWork(db.sessions) as uow, pytest.raises(ValueError, match="not loaded"):
        uow.change_requests.save(new_request())


def test_search_filters_sorts_and_paginates(db: Database) -> None:
    oldest = new_request(RULE, minutes=0)
    middle = new_request(RECORD, minutes=1)
    newest = new_request(LbBackend.of("billing-tg", "10.0.0.5", 80), minutes=2)
    store(db, oldest, middle, newest)

    with SqlUnitOfWork(db.sessions) as uow:
        repo = uow.change_requests
        page = repo.search(status=None, kind=None, limit=2, offset=0)
        assert ([cr.id for cr in page.items], page.total) == ([newest.id, middle.id], 3)
        rest = repo.search(status=None, kind=None, limit=2, offset=2)
        assert [cr.id for cr in rest.items] == [oldest.id]
        dns = repo.search(status=S.VALIDATED, kind="dns_record", limit=10, offset=0)
        assert [cr.id for cr in dns.items] == [middle.id]
        assert repo.search(status=S.APPROVED, kind=None, limit=10, offset=0).total == 0
        assert repo.search(status=None, kind=None, limit=10, offset=0, requester="alice").total == 3
        assert repo.search(status=None, kind=None, limit=10, offset=0, requester="bob").total == 0


def test_find_active_ignores_finished_requests(db: Database) -> None:
    finished = new_request()
    finished.cancel("alice", reason="no longer needed", at=T0)
    live = new_request()
    store(db, finished, live)

    with SqlUnitOfWork(db.sessions) as uow:
        assert [cr.id for cr in uow.change_requests.find_active_for(RULE)] == [live.id]
        assert uow.change_requests.find_active_for(RECORD) == []


def test_concurrent_updates_are_refused_optimistic_locking(db: Database) -> None:
    """Two approvers load the same change and both approve: only the first one wins."""
    cr = new_request()
    cr.mark_planned(plan=PLAN, at=T0)
    store(db, cr)

    with SqlUnitOfWork(db.sessions) as first, SqlUnitOfWork(db.sessions) as second:
        mine = first.change_requests.get(cr.id)
        theirs = second.change_requests.get(cr.id)
        assert mine is not None and theirs is not None

        mine.approve("bob", at=T0)
        first.change_requests.save(mine)
        first.commit()

        theirs.reject("carol", reason="too late", at=T0)
        second.change_requests.save(theirs)
        with pytest.raises(ConflictError, match="modified by someone else"):
            second.commit()


def test_two_live_requests_on_one_resource_are_refused_by_the_database(db: Database) -> None:
    """Both submissions passed the policy check at the same time: the index stops the second."""
    store(db, new_request())

    with pytest.raises(ConflictError, match="same resource"):
        store(db, new_request())


def test_other_integrity_errors_are_not_hidden(db: Database) -> None:
    cr = new_request()
    store(db, cr)

    duplicate = new_request(RECORD)
    duplicate.id = cr.id  # same primary key
    with pytest.raises(IntegrityError):
        store(db, duplicate)
