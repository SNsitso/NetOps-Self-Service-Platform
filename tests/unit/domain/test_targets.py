"""Value objects describing what a change request targets."""

from ipaddress import IPv4Address

import pytest

from netops.domain.dns.record import DnsRecord, DnsRecordType
from netops.domain.errors import InvalidValueError
from netops.domain.firewall.rule import Direction, FirewallRule
from netops.domain.load_balancer.backend import LbBackend
from netops.domain.shared.network import Cidr, PortRange, Protocol


def https_rule(**overrides: object) -> FirewallRule:
    fields: dict[str, object] = {
        "security_group": "billing-frontend",
        "direction": Direction.INGRESS,
        "protocol": Protocol.TCP,
        "ports": PortRange.single(443),
        "peer": Cidr.parse("10.20.0.0/16"),
        "description": "HTTPS from the office network",
    }
    fields.update(overrides)
    return FirewallRule(**fields)  # type: ignore[arg-type]


class TestFirewallRule:
    def test_valid_rule(self) -> None:
        rule = https_rule()
        assert rule.KIND == "firewall_rule"
        assert not rule.is_world_open

    @pytest.mark.parametrize("name", ["", "A", "Billing", "-billing", "billing_frontend", "x" * 64])
    def test_security_group_name_is_validated(self, name: str) -> None:
        with pytest.raises(InvalidValueError, match="security group"):
            https_rule(security_group=name)

    @pytest.mark.parametrize("protocol", [Protocol.TCP, Protocol.UDP])
    def test_tcp_and_udp_need_ports(self, protocol: Protocol) -> None:
        with pytest.raises(InvalidValueError, match="ports"):
            https_rule(protocol=protocol, ports=None)

    @pytest.mark.parametrize("protocol", [Protocol.ICMP, Protocol.ALL])
    def test_icmp_and_all_take_no_ports(self, protocol: Protocol) -> None:
        with pytest.raises(InvalidValueError, match="ports"):
            https_rule(protocol=protocol)
        assert https_rule(protocol=protocol, ports=None).ports is None

    def test_description_is_a_single_short_line(self) -> None:
        with pytest.raises(InvalidValueError, match="description"):
            https_rule(description="line one\nline two")
        with pytest.raises(InvalidValueError, match="description"):
            https_rule(description="x" * 256)

    def test_world_open_rule(self) -> None:
        assert https_rule(peer=Cidr.parse("0.0.0.0/0")).is_world_open

    def test_resource_key_identifies_the_rule(self) -> None:
        assert https_rule().resource_key == https_rule(description="other").resource_key
        assert https_rule().resource_key != https_rule(ports=PortRange.single(80)).resource_key


class TestDnsRecord:
    def test_a_record_is_normalised(self) -> None:
        record = DnsRecord(zone="Internal.Example.COM.", name="Billing", type=DnsRecordType.A,
                           value="10.20.1.15", ttl=300)  # fmt: skip
        assert record.zone == "internal.example.com"
        assert record.name == "billing"
        assert record.fqdn == "billing.internal.example.com"
        assert record.KIND == "dns_record"

    def test_apex_record(self) -> None:
        record = DnsRecord(zone="example.com", name="@", type=DnsRecordType.A, value="10.0.0.1")
        assert record.is_apex
        assert record.fqdn == "example.com"

    @pytest.mark.parametrize(
        ("rtype", "value"),
        [
            (DnsRecordType.A, "2001:db8::1"),
            (DnsRecordType.A, "not-an-ip"),
            (DnsRecordType.AAAA, "10.0.0.1"),
            (DnsRecordType.CNAME, "10.0.0.1"),
            (DnsRecordType.CNAME, "bad_host.example.com"),
        ],
    )
    def test_value_must_match_the_record_type(self, rtype: DnsRecordType, value: str) -> None:
        with pytest.raises(InvalidValueError, match="value"):
            DnsRecord(zone="example.com", name="www", type=rtype, value=value)

    def test_cname_target_is_normalised(self) -> None:
        record = DnsRecord(zone="example.com", name="www", type=DnsRecordType.CNAME,
                           value="LB.Example.com.")  # fmt: skip
        assert record.value == "lb.example.com"

    @pytest.mark.parametrize(
        "name", ["-www", "www-", "w w", "a" * 64, "", "under_score", "x.." + "y"]
    )
    def test_invalid_names(self, name: str) -> None:
        with pytest.raises(InvalidValueError, match="name"):
            DnsRecord(zone="example.com", name=name, type=DnsRecordType.A, value="10.0.0.1")

    @pytest.mark.parametrize("zone", ["com", "", "exa mple.com"])
    def test_invalid_zones(self, zone: str) -> None:
        with pytest.raises(InvalidValueError, match="zone"):
            DnsRecord(zone=zone, name="www", type=DnsRecordType.A, value="10.0.0.1")

    @pytest.mark.parametrize("ttl", [0, 59, 86401])
    def test_ttl_bounds(self, ttl: int) -> None:
        with pytest.raises(InvalidValueError, match="ttl"):
            DnsRecord(zone="example.com", name="www", type=DnsRecordType.A, value="10.0.0.1",
                      ttl=ttl)  # fmt: skip

    def test_fqdn_longer_than_253_characters_is_rejected(self) -> None:
        name = ".".join(["a" * 60] * 4)
        with pytest.raises(InvalidValueError, match="253"):
            DnsRecord(zone="example.com", name=name, type=DnsRecordType.A, value="10.0.0.1")

    def test_resource_key_is_name_and_type(self) -> None:
        a = DnsRecord(zone="example.com", name="www", type=DnsRecordType.A, value="10.0.0.1")
        b = DnsRecord(zone="example.com", name="www", type=DnsRecordType.A, value="10.0.0.2")
        assert a.resource_key == b.resource_key == ("www.example.com", "A")


class TestLbBackend:
    def test_valid_backend(self) -> None:
        backend = LbBackend.of("billing-api", "10.20.3.4", 8080)
        assert backend.address == IPv4Address("10.20.3.4")
        assert backend.port.number == 8080
        assert backend.KIND == "lb_backend"
        assert backend.resource_key == ("billing-api", "10.20.3.4", 8080)

    @pytest.mark.parametrize("name", ["", "-api", "api-", "a" * 33, "api_v2"])
    def test_target_group_name_is_validated(self, name: str) -> None:
        with pytest.raises(InvalidValueError, match="target group"):
            LbBackend.of(name, "10.20.3.4", 8080)

    def test_address_must_be_an_ip(self) -> None:
        with pytest.raises(InvalidValueError, match="address"):
            LbBackend.of("billing-api", "billing.internal", 8080)

    def test_port_is_validated(self) -> None:
        with pytest.raises(InvalidValueError, match="port"):
            LbBackend.of("billing-api", "10.20.3.4", 70000)
