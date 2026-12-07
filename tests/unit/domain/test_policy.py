"""Validation policy: what a change request may and may not do, rule by rule."""

from datetime import UTC, datetime
from uuid import uuid4

import pytest

from netops.domain.change_request.change_request import ChangeRequest
from netops.domain.change_request.policy import ChangePolicy
from netops.domain.change_request.status import ChangeRequestStatus
from netops.domain.change_request.target import ChangeAction, ChangeTarget
from netops.domain.dns.policy import DnsPolicy
from netops.domain.dns.record import DnsRecord, DnsRecordType
from netops.domain.firewall.policy import FirewallPolicy
from netops.domain.firewall.rule import Direction, FirewallRule
from netops.domain.load_balancer.backend import LbBackend
from netops.domain.load_balancer.policy import LbPolicy
from netops.domain.shared.network import Cidr, PortRange, Protocol
from netops.domain.shared.policy import Violation

T0 = datetime(2026, 12, 7, 9, 0, tzinfo=UTC)
CREATE = ChangeAction.CREATE
DELETE = ChangeAction.DELETE


def rule(
    peer: str = "10.20.0.0/16",
    ports: str | None = "443",
    protocol: Protocol = Protocol.TCP,
    direction: Direction = Direction.INGRESS,
) -> FirewallRule:
    return FirewallRule(
        security_group="billing-frontend",
        direction=direction,
        protocol=protocol,
        ports=PortRange.parse(ports) if ports else None,
        peer=Cidr.parse(peer),
    )


def record(
    name: str = "billing",
    type_: DnsRecordType = DnsRecordType.A,
    value: str = "10.20.0.10",
    zone: str = "internal.example.com",
) -> DnsRecord:
    return DnsRecord(zone=zone, name=name, type=type_, value=value)


def codes(violations: list[Violation] | tuple[Violation, ...]) -> set[str]:
    return {v.code for v in violations}


class TestViolation:
    def test_renders_code_and_message(self) -> None:
        assert str(Violation("FW-001", "world-open ingress")) == "FW-001: world-open ingress"

    @pytest.mark.parametrize(("code", "message"), [("", "msg"), ("FW-001", " ")])
    def test_needs_a_code_and_a_message(self, code: str, message: str) -> None:
        with pytest.raises(ValueError, match="violation"):
            Violation(code, message)


class TestFirewallPolicy:
    policy = FirewallPolicy()

    def test_a_reasonable_rule_passes(self) -> None:
        assert self.policy.check(rule(), CREATE) == []

    @pytest.mark.parametrize("peer", ["0.0.0.0/0", "::/0"])
    def test_world_open_https_is_allowed(self, peer: str) -> None:
        assert self.policy.check(rule(peer=peer, ports="443"), CREATE) == []

    @pytest.mark.parametrize(
        ("ports", "protocol"),
        [("8080", Protocol.TCP), ("80-443", Protocol.TCP), ("443", Protocol.UDP)],
    )
    def test_fw001_world_open_ingress_only_for_web_ports(
        self, ports: str, protocol: Protocol
    ) -> None:
        found = self.policy.check(rule(peer="0.0.0.0/0", ports=ports, protocol=protocol), CREATE)
        assert "FW-001" in codes(found)

    def test_fw001_world_open_egress_is_fine(self) -> None:
        r = rule(peer="0.0.0.0/0", ports="8080", direction=Direction.EGRESS)
        assert self.policy.check(r, CREATE) == []

    @pytest.mark.parametrize("peer", ["169.254.169.254/32", "127.0.0.0/8", "fe80::/64", "::1/128"])
    def test_fw002_forbidden_networks(self, peer: str) -> None:
        assert codes(self.policy.check(rule(peer=peer), CREATE)) == {"FW-002"}

    def test_fw002_forbidden_networks_are_configurable(self) -> None:
        policy = FirewallPolicy(forbidden_cidrs=(Cidr.parse("10.99.0.0/16"),))
        assert codes(policy.check(rule(peer="10.99.1.0/24"), CREATE)) == {"FW-002"}
        assert codes(policy.check(rule(peer="10.0.0.0/8"), CREATE)) == {"FW-002"}  # overlaps
        assert policy.check(rule(peer="10.20.0.0/16"), CREATE) == []

    @pytest.mark.parametrize(
        ("peer", "ports"),
        [
            ("10.0.0.0/8", "22"),  # private but far too wide
            ("8.8.8.0/24", "5432"),  # narrow but public
            ("10.20.0.0/16", "3000-3400"),  # range that includes 3306 and 3389
            ("fd00::/48", "22"),  # IPv6 private but wider than /64
        ],
    )
    def test_fw003_sensitive_ports_need_a_narrow_private_source(
        self, peer: str, ports: str
    ) -> None:
        assert "FW-003" in codes(self.policy.check(rule(peer=peer, ports=ports), CREATE))

    @pytest.mark.parametrize(("peer", "ports"), [("10.20.30.0/24", "22"), ("fd00:1::/64", "3389")])
    def test_fw003_sensitive_ports_from_a_narrow_private_source_pass(
        self, peer: str, ports: str
    ) -> None:
        assert self.policy.check(rule(peer=peer, ports=ports), CREATE) == []

    def test_fw003_world_open_ssh_reports_both_reasons(self) -> None:
        found = self.policy.check(rule(peer="0.0.0.0/0", ports="22"), CREATE)
        assert codes(found) == {"FW-001", "FW-003"}

    def test_fw004_all_protocols_on_ingress_is_forbidden(self) -> None:
        found = self.policy.check(rule(protocol=Protocol.ALL, ports=None), CREATE)
        assert codes(found) == {"FW-004"}

    def test_fw004_all_protocols_on_egress_is_fine(self) -> None:
        r = rule(protocol=Protocol.ALL, ports=None, direction=Direction.EGRESS)
        assert self.policy.check(r, CREATE) == []

    def test_icmp_ingress_is_fine(self) -> None:
        assert self.policy.check(rule(protocol=Protocol.ICMP, ports=None), CREATE) == []

    def test_fw005_port_ranges_are_limited(self) -> None:
        found = self.policy.check(rule(ports="40000-50000"), CREATE)
        assert codes(found) == {"FW-005"}

    def test_deleting_a_rule_is_never_blocked_by_content_rules(self) -> None:
        # Removing a dangerous rule must stay possible: that is how it gets cleaned up.
        assert self.policy.check(rule(peer="0.0.0.0/0", ports="22"), DELETE) == []


class TestDnsPolicy:
    policy = DnsPolicy()

    def test_a_simple_record_passes(self) -> None:
        assert self.policy.check(record(), CREATE) == []

    def test_dns001_cname_at_the_zone_apex_is_forbidden(self) -> None:
        r = record(name="@", type_=DnsRecordType.CNAME, value="lb.example.net")
        assert codes(self.policy.check(r, CREATE)) == {"DNS-001"}

    def test_dns002_only_managed_zones_when_configured(self) -> None:
        policy = DnsPolicy(managed_zones=frozenset({"Internal.Example.com."}))
        assert policy.check(record(), CREATE) == []
        outside = record(zone="example.org")
        assert codes(policy.check(outside, CREATE)) == {"DNS-002"}
        assert codes(policy.check(outside, DELETE)) == {"DNS-002"}  # scope applies to deletes

    def test_dns003_cname_pointing_to_itself(self) -> None:
        r = record(name="www", type_=DnsRecordType.CNAME, value="www.internal.example.com.")
        assert codes(self.policy.check(r, CREATE)) == {"DNS-003"}

    def test_deleting_a_record_skips_content_rules(self) -> None:
        r = record(name="@", type_=DnsRecordType.CNAME, value="lb.example.net")
        assert self.policy.check(r, DELETE) == []


class TestLbPolicy:
    policy = LbPolicy()

    @pytest.mark.parametrize("address", ["10.20.0.10", "192.168.1.5", "fd00::10"])
    def test_private_backends_pass(self, address: str) -> None:
        assert self.policy.check(LbBackend.of("billing-tg", address, 8080), CREATE) == []

    @pytest.mark.parametrize("address", ["8.8.8.8", "2001:4860::8888"])
    def test_lb001_backend_must_be_private(self, address: str) -> None:
        found = self.policy.check(LbBackend.of("billing-tg", address, 8080), CREATE)
        assert codes(found) == {"LB-001"}

    @pytest.mark.parametrize("address", ["127.0.0.1", "169.254.169.254", "0.0.0.0", "::1"])
    def test_lb002_reserved_addresses(self, address: str) -> None:
        found = self.policy.check(LbBackend.of("billing-tg", address, 8080), CREATE)
        assert codes(found) == {"LB-002"}

    def test_deleting_a_backend_is_never_blocked(self) -> None:
        assert self.policy.check(LbBackend.of("billing-tg", "8.8.8.8", 80), DELETE) == []


def request(target: ChangeTarget, action: ChangeAction = CREATE) -> ChangeRequest:
    return ChangeRequest.submit(
        id=uuid4(),
        requester="alice",
        action=action,
        target=target,
        justification="A change needed for the quarterly release",
        at=T0,
    )


class TestChangePolicy:
    policy = ChangePolicy()

    @pytest.mark.parametrize(
        ("target", "code"),
        [
            (rule(peer="0.0.0.0/0", ports="8080"), "FW-001"),
            (record(name="@", type_=DnsRecordType.CNAME, value="lb.example.net"), "DNS-001"),
            (LbBackend.of("billing-tg", "8.8.8.8", 80), "LB-001"),
        ],
    )
    def test_dispatches_to_the_policy_of_each_bounded_context(
        self, target: ChangeTarget, code: str
    ) -> None:
        assert codes(self.policy.evaluate(request(target), pending=[])) == {code}

    def test_chg001_conflicting_request_in_progress(self) -> None:
        other = request(rule())
        found = self.policy.evaluate(request(rule()), pending=[other])
        assert codes(found) == {"CHG-001"}
        assert str(other.id) in found[0].message

    def test_conflict_detection_compares_the_resource_not_the_action(self) -> None:
        other = request(rule(), action=DELETE)
        assert codes(self.policy.evaluate(request(rule()), pending=[other])) == {"CHG-001"}

    def test_no_conflict_with_other_resources_finished_requests_or_itself(self) -> None:
        cr = request(rule())
        finished = request(rule())
        finished.cancel("alice", reason="Not needed any more", at=T0)
        unrelated = request(rule(peer="10.30.0.0/16"))
        other_kind = request(record())

        assert self.policy.evaluate(cr, pending=[cr, finished, unrelated, other_kind]) == ()

    def test_screen_validates_a_clean_request(self) -> None:
        cr = request(rule())
        self.policy.screen(cr, pending=[], at=T0)

        assert cr.status is ChangeRequestStatus.VALIDATED
        assert cr.violations == ()

    def test_screen_invalidates_and_keeps_every_violation(self) -> None:
        cr = request(rule(peer="0.0.0.0/0", ports="22"))
        self.policy.screen(cr, pending=[], at=T0)

        assert cr.status is ChangeRequestStatus.INVALID
        assert codes(cr.violations) == {"FW-001", "FW-003"}
