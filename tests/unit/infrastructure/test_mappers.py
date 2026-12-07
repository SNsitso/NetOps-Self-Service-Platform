"""Domain <-> database row mapping, without a database."""

import importlib.util
from pathlib import Path
from uuid import uuid4

import pytest

from netops.domain.change_request.change_request import ChangeRequest
from netops.domain.change_request.policy import ChangePolicy
from netops.domain.change_request.target import ChangeAction, ChangeTarget
from netops.domain.dns.record import DnsRecord, DnsRecordType
from netops.domain.firewall.rule import Direction, FirewallRule
from netops.domain.load_balancer.backend import LbBackend
from netops.domain.shared.network import Cidr, PortRange, Protocol
from netops.infrastructure.db import mappers
from netops.infrastructure.db.models import ACTIVE_STATUSES
from tests.fakes import T0

TARGETS: list[ChangeTarget] = [
    FirewallRule(
        security_group="payments-api",
        direction=Direction.INGRESS,
        protocol=Protocol.TCP,
        ports=PortRange.parse("8000-8080"),
        peer=Cidr.parse("10.20.0.0/16"),
        description="billing",
    ),
    FirewallRule(
        security_group="payments-api",
        direction=Direction.EGRESS,
        protocol=Protocol.ICMP,
        ports=None,
        peer=Cidr.parse("2001:db8::/32"),
    ),
    DnsRecord(zone="internal.example.com", name="@", type=DnsRecordType.AAAA, value="fd00::1"),
    LbBackend.of("billing-tg", "10.0.0.5", 8080),
]


@pytest.mark.parametrize("target", TARGETS)
def test_targets_survive_a_round_trip_through_json(target: ChangeTarget) -> None:
    assert mappers.target_from_json(mappers.target_to_json(target)) == target


def test_unknown_kind_in_the_database_is_an_error() -> None:
    with pytest.raises(ValueError, match="unknown target kind"):
        mappers.target_from_json({"kind": "vpn"})


def test_a_change_request_survives_a_round_trip_with_its_history() -> None:
    cr = ChangeRequest.submit(
        id=uuid4(),
        requester="alice",
        action=ChangeAction.DELETE,
        target=TARGETS[0],
        justification="Decommission the old billing frontend",
        at=T0,
    )
    ChangePolicy().screen(cr, pending=[], at=T0)

    row = mappers.to_row(cr)
    back = mappers.to_domain(row)

    assert back == cr
    assert (back.status, back.action, back.target, back.history) == (
        cr.status,
        cr.action,
        cr.target,
        cr.history,
    )
    assert row.resource_key == "payments-api|ingress|tcp|8000-8080|10.20.0.0/16"


def test_updates_only_append_new_history_entries() -> None:
    cr = ChangeRequest.submit(
        id=uuid4(),
        requester="alice",
        action=ChangeAction.CREATE,
        target=TARGETS[3],
        justification="Add a backend for the billing service",
        at=T0,
    )
    row = mappers.to_row(cr)
    first_entry = row.history[0]
    cr.cancel("alice", reason="Not needed", at=T0)

    mappers.update_row(row, cr)

    assert [h.position for h in row.history] == [0, 1]
    assert row.history[0] is first_entry  # existing rows are never rewritten
    assert row.status == "cancelled"


def test_the_migration_uses_the_same_active_statuses_as_the_domain() -> None:
    path = (
        Path(__file__).parents[3]
        / "src/netops/infrastructure/db/migrations/versions/0001_create_change_requests.py"
    )
    spec = importlib.util.spec_from_file_location("migration_0001", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)

    assert ", ".join(repr(s) for s in ACTIVE_STATUSES) == module.ACTIVE
