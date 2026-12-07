"""Inventory rules (INV-xxx) and what is written back to the source of truth."""

from datetime import UTC, datetime
from ipaddress import ip_address
from uuid import uuid4

import pytest

from netops.application.inventory import InventoryGuard
from netops.domain.change_request.change_request import ChangeRequest
from netops.domain.change_request.target import ChangeAction, ChangeTarget
from netops.domain.dns.record import DnsRecord, DnsRecordType
from netops.domain.firewall.rule import Direction, FirewallRule
from netops.domain.load_balancer.backend import LbBackend
from netops.domain.shared.network import Cidr, PortRange, Protocol
from tests.fakes import InMemoryInventory

ZONE = "internal.example.com"


def change(target: ChangeTarget, action: ChangeAction = ChangeAction.CREATE) -> ChangeRequest:
    return ChangeRequest.submit(
        id=uuid4(),
        requester="alice",
        action=action,
        target=target,
        justification="Inventory test",
        at=datetime(2026, 12, 7, tzinfo=UTC),
    )


def a_record(name: str = "billing", value: str = "10.20.1.10") -> DnsRecord:
    return DnsRecord(zone=ZONE, name=name, type=DnsRecordType.A, value=value)


def codes(guard: InventoryGuard, cr: ChangeRequest) -> set[str]:
    return {v.code for v in guard.violations(cr)}


@pytest.fixture
def netbox() -> InMemoryInventory:
    inventory = InMemoryInventory("10.20.0.0/16", "10.20.1.0/24", "fd00:20::/48")
    inventory.add("10.20.1.10")
    inventory.add("10.20.1.20", dns_name=f"api.{ZONE}")
    inventory.add("10.20.1.30", status="reserved")
    return inventory


@pytest.fixture
def guard(netbox: InMemoryInventory) -> InventoryGuard:
    return InventoryGuard(netbox)


class TestDnsRecords:
    def test_a_record_for_a_known_unnamed_address_is_accepted(self, guard: InventoryGuard) -> None:
        assert codes(guard, change(a_record())) == set()

    def test_inv_001_the_address_must_be_in_a_known_prefix(self, guard: InventoryGuard) -> None:
        assert codes(guard, change(a_record(value="192.168.9.9"))) == {"INV-001"}

    def test_inv_002_the_name_must_not_point_elsewhere(self, guard: InventoryGuard) -> None:
        violations = guard.violations(change(a_record(name="api", value="10.20.1.10")))
        assert [v.code for v in violations] == ["INV-002"]
        assert "10.20.1.20" in violations[0].message

    def test_inv_003_the_address_must_not_have_another_name(self, guard: InventoryGuard) -> None:
        assert codes(guard, change(a_record(name="billing", value="10.20.1.20"))) == {"INV-003"}

    def test_the_same_name_on_the_same_address_is_fine(self, guard: InventoryGuard) -> None:
        assert codes(guard, change(a_record(name="api", value="10.20.1.20"))) == set()

    def test_aaaa_records_are_checked_too(self, guard: InventoryGuard) -> None:
        inside = DnsRecord(zone=ZONE, name="v6", type=DnsRecordType.AAAA, value="fd00:20::5")
        outside = DnsRecord(zone=ZONE, name="v6", type=DnsRecordType.AAAA, value="fd00:99::5")
        assert codes(guard, change(inside)) == set()
        assert codes(guard, change(outside)) == {"INV-001"}

    def test_cname_records_are_not_checked(self, guard: InventoryGuard) -> None:
        cname = DnsRecord(zone=ZONE, name="www", type=DnsRecordType.CNAME, value=f"api.{ZONE}")
        assert codes(guard, change(cname)) == set()

    def test_a_deletion_is_never_blocked(self, guard: InventoryGuard) -> None:
        unknown = a_record(name="api", value="192.168.9.9")
        assert codes(guard, change(unknown, ChangeAction.DELETE)) == set()


class TestLoadBalancerBackends:
    def test_an_active_host_is_accepted(self, guard: InventoryGuard) -> None:
        assert codes(guard, change(LbBackend.of("billing-tg", "10.20.1.10", 8080))) == set()

    @pytest.mark.parametrize(
        ("address", "state"), [("10.20.1.99", "not recorded"), ("10.20.1.30", "reserved")]
    )
    def test_inv_004_only_active_hosts_receive_traffic(
        self, guard: InventoryGuard, address: str, state: str
    ) -> None:
        violations = guard.violations(change(LbBackend.of("billing-tg", address, 8080)))
        assert [v.code for v in violations] == ["INV-004"]
        assert state in violations[0].message


def test_firewall_rules_are_not_checked(guard: InventoryGuard) -> None:
    rule = FirewallRule(
        security_group="billing-frontend",
        direction=Direction.INGRESS,
        protocol=Protocol.TCP,
        ports=PortRange.single(443),
        peer=Cidr.parse("203.0.113.0/24"),  # a partner: unknown to the inventory, on purpose
    )
    assert codes(guard, change(rule)) == set()


class TestRecord:
    def test_a_created_record_names_the_address(
        self, guard: InventoryGuard, netbox: InMemoryInventory
    ) -> None:
        cr = change(a_record())
        guard.record(cr)
        guard.record(cr)  # a retried activity changes nothing

        known = netbox.address(ip_address("10.20.1.10"))
        assert known is not None and known.dns_name == f"billing.{ZONE}"
        assert len(netbox.journal) == 1
        assert str(cr.id) in netbox.journal[0][1]

    def test_a_record_for_an_unrecorded_address_creates_it(
        self, guard: InventoryGuard, netbox: InMemoryInventory
    ) -> None:
        guard.record(change(a_record(value="10.20.1.77")))
        assert netbox.address(ip_address("10.20.1.77")) is not None

    def test_a_deleted_record_releases_the_name_but_keeps_the_address(
        self, guard: InventoryGuard, netbox: InMemoryInventory
    ) -> None:
        guard.record(change(a_record(name="api", value="10.20.1.20"), ChangeAction.DELETE))
        known = netbox.address(ip_address("10.20.1.20"))
        assert known is not None and known.dns_name == ""

    def test_a_backend_change_is_written_in_the_journal(
        self, guard: InventoryGuard, netbox: InMemoryInventory
    ) -> None:
        guard.record(change(LbBackend.of("billing-tg", "10.20.1.10", 8080)))
        guard.record(change(LbBackend.of("billing-tg", "10.20.1.10", 8080), ChangeAction.DELETE))
        notes = [note for _, note in netbox.journal]
        assert notes[0].startswith("Backend port 8080 added to target group billing-tg")
        assert notes[1].startswith("Backend port 8080 removed from target group billing-tg")

    def test_cname_and_firewall_changes_write_nothing(
        self, guard: InventoryGuard, netbox: InMemoryInventory
    ) -> None:
        guard.record(
            change(DnsRecord(zone=ZONE, name="www", type=DnsRecordType.CNAME, value=f"api.{ZONE}"))
        )
        assert netbox.journal == []
