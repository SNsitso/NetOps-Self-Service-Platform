"""Shared network value objects: Cidr, Port, PortRange, Protocol."""

import pytest

from netops.domain.errors import InvalidValueError
from netops.domain.shared.network import Cidr, Port, PortRange, Protocol


class TestCidr:
    @pytest.mark.parametrize(
        ("raw", "expected"),
        [
            ("10.0.0.0/24", "10.0.0.0/24"),
            (" 192.168.1.0/28 ", "192.168.1.0/28"),
            ("0.0.0.0/0", "0.0.0.0/0"),
            ("2001:db8::/32", "2001:db8::/32"),
            ("10.1.2.3/32", "10.1.2.3/32"),
        ],
    )
    def test_parses_valid_networks(self, raw: str, expected: str) -> None:
        assert str(Cidr.parse(raw)) == expected

    @pytest.mark.parametrize(
        "raw",
        [
            "10.0.0.5/24",  # host bits set: ambiguous, probably a typo
            "10.0.0.0/33",
            "300.0.0.0/8",
            "not-a-cidr",
            "",
            "10.0.0.1",  # prefix length must be explicit
        ],
    )
    def test_rejects_invalid_networks(self, raw: str) -> None:
        with pytest.raises(InvalidValueError, match="CIDR"):
            Cidr.parse(raw)

    @pytest.mark.parametrize("raw", ["0.0.0.0/0", "::/0"])
    def test_detects_the_whole_internet(self, raw: str) -> None:
        assert Cidr.parse(raw).is_any

    def test_private_and_public_ranges(self) -> None:
        assert Cidr.parse("10.20.0.0/16").is_private
        assert Cidr.parse("fd00::/8").is_private
        assert not Cidr.parse("8.8.8.0/24").is_private

    def test_overlap_and_containment(self) -> None:
        big = Cidr.parse("10.0.0.0/8")
        small = Cidr.parse("10.1.0.0/16")
        other = Cidr.parse("192.168.0.0/16")
        v6 = Cidr.parse("2001:db8::/32")

        assert big.overlaps(small)
        assert small.overlaps(big)
        assert not big.overlaps(other)
        assert not big.overlaps(v6)  # different IP versions never overlap
        assert big.contains(small)
        assert not small.contains(big)
        assert not big.contains(v6)
        assert small.prefix_length == 16

    def test_value_objects_are_equal_by_value(self) -> None:
        assert Cidr.parse("10.0.0.0/24") == Cidr.parse("10.0.0.0/24")
        assert len({Cidr.parse("10.0.0.0/24"), Cidr.parse("10.0.0.0/24")}) == 1


class TestPort:
    @pytest.mark.parametrize("number", [1, 22, 443, 65535])
    def test_valid_ports(self, number: int) -> None:
        assert Port(number).number == number

    @pytest.mark.parametrize("number", [0, -1, 65536, True])
    def test_invalid_ports(self, number: int) -> None:
        with pytest.raises(InvalidValueError, match="port"):
            Port(number)


class TestPortRange:
    def test_single_port(self) -> None:
        r = PortRange.single(443)
        assert r.is_single
        assert r.size == 1
        assert str(r) == "443"

    @pytest.mark.parametrize(
        ("raw", "first", "last"),
        [("443", 443, 443), ("8000-8080", 8000, 8080), (" 53 ", 53, 53)],
    )
    def test_parse(self, raw: str, first: int, last: int) -> None:
        r = PortRange.parse(raw)
        assert (r.first.number, r.last.number) == (first, last)

    @pytest.mark.parametrize("raw", ["8080-8000", "abc", "1-2-3", "0-10", ""])
    def test_parse_rejects_invalid_ranges(self, raw: str) -> None:
        with pytest.raises(InvalidValueError):
            PortRange.parse(raw)

    def test_contains_and_overlaps(self) -> None:
        r = PortRange.parse("8000-8080")
        assert r.contains(8000)
        assert r.contains(8080)
        assert not r.contains(443)
        assert r.overlaps(PortRange.parse("8080-9000"))
        assert not r.overlaps(PortRange.single(443))
        assert r.size == 81
        assert str(r) == "8000-8080"


class TestProtocol:
    def test_only_tcp_and_udp_use_ports(self) -> None:
        assert Protocol.TCP.uses_ports
        assert Protocol.UDP.uses_ports
        assert not Protocol.ICMP.uses_ports
        assert not Protocol.ALL.uses_ports
