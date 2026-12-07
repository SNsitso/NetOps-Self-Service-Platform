"""NetBox adapter against a scripted NetBox REST API (httpx2 MockTransport)."""

from __future__ import annotations

import json
from collections.abc import Callable
from ipaddress import ip_address, ip_interface, ip_network
from typing import Any

import httpx2
import pytest

from netops.application.errors import InventoryError
from netops.infrastructure.inventory.netbox import NetBoxInventory, authorization


class FakeNetBox:
    """The few NetBox endpoints the adapter uses, with the same filters and payloads."""

    def __init__(self) -> None:
        self.prefixes = ["10.20.0.0/16", "10.20.1.0/24", "10.99.0.0/16"]
        self.ips: dict[int, dict[str, Any]] = {}
        self.journal: list[dict[str, Any]] = []
        self.requests: list[httpx2.Request] = []
        self.fail: Callable[[httpx2.Request], httpx2.Response | None] = lambda _: None

    def add_ip(self, address: str, dns_name: str = "", status: str = "active") -> int:
        ip_id = len(self.ips) + 1
        self.ips[ip_id] = {
            "id": ip_id,
            "address": address,
            "dns_name": dns_name,
            "status": {"value": status, "label": status.title()},
        }
        return ip_id

    def handle(self, request: httpx2.Request) -> httpx2.Response:
        self.requests.append(request)
        if (failure := self.fail(request)) is not None:
            return failure
        path, params = request.url.path, dict(request.url.params)
        body = json.loads(request.content) if request.content else {}
        match request.method, path:
            case "GET", "/api/ipam/prefixes/":
                host = ip_address(params["contains"])
                found = [{"prefix": p} for p in self.prefixes if host in ip_network(p)]
                return page(found)
            case "GET", "/api/ipam/ip-addresses/":
                items = list(self.ips.values())
                if "address" in params:
                    items = [
                        i for i in items if str(ip_interface(i["address"]).ip) == params["address"]
                    ]
                if "dns_name" in params:
                    items = [i for i in items if i["dns_name"] == params["dns_name"]]
                return page(items)
            case "POST", "/api/ipam/ip-addresses/":
                ip_id = self.add_ip(body["address"], body["dns_name"], body["status"])
                return httpx2.Response(201, json=self.ips[ip_id])
            case "PATCH", _ if path.startswith("/api/ipam/ip-addresses/"):
                ip_id = int(path.rstrip("/").rsplit("/", 1)[1])
                self.ips[ip_id].update(body)
                return httpx2.Response(200, json=self.ips[ip_id])
            case "GET", "/api/extras/journal-entries/":
                return page(
                    [
                        e
                        for e in self.journal
                        if str(e["assigned_object_id"]) == params["assigned_object_id"]
                    ]
                )
            case "POST", "/api/extras/journal-entries/":
                self.journal.append(body)
                return httpx2.Response(201, json=body)
        return httpx2.Response(404, json={"detail": "Not found."})

    def writes(self) -> list[str]:
        return [f"{r.method} {r.url.path}" for r in self.requests if r.method != "GET"]


def page(results: list[dict[str, Any]]) -> httpx2.Response:
    return httpx2.Response(200, json={"count": len(results), "results": results})


@pytest.fixture
def netbox() -> FakeNetBox:
    fake = FakeNetBox()
    fake.add_ip("10.20.1.10/24")
    fake.add_ip("10.20.1.20/24", dns_name="api.internal.example.com")
    fake.add_ip("10.20.1.30/24", status="reserved")
    return fake


@pytest.fixture
def inventory(netbox: FakeNetBox) -> NetBoxInventory:
    client = httpx2.Client(
        base_url="https://netbox.test", transport=httpx2.MockTransport(netbox.handle)
    )
    return NetBoxInventory(client)


IP = ip_address


class TestReads:
    def test_the_most_specific_prefix_wins(self, inventory: NetBoxInventory) -> None:
        assert inventory.prefix_of(IP("10.20.1.5")) == ip_network("10.20.1.0/24")
        assert inventory.prefix_of(IP("10.20.7.5")) == ip_network("10.20.0.0/16")
        assert inventory.prefix_of(IP("192.168.1.1")) is None

    def test_only_the_global_table_is_searched(
        self, inventory: NetBoxInventory, netbox: FakeNetBox
    ) -> None:
        inventory.prefix_of(IP("10.20.1.5"))
        assert netbox.requests[-1].url.params["vrf_id"] == "null"

    def test_an_address_is_found_whatever_its_mask(self, inventory: NetBoxInventory) -> None:
        known = inventory.address(IP("10.20.1.30"))
        assert known is not None
        assert (str(known.address), known.dns_name, known.status) == ("10.20.1.30", "", "reserved")
        assert inventory.address(IP("10.20.1.99")) is None

    def test_addresses_by_name(self, inventory: NetBoxInventory) -> None:
        [named] = inventory.addresses_named("api.internal.example.com")
        assert str(named.address) == "10.20.1.20"


class TestWrites:
    def test_naming_a_known_address_patches_it_and_writes_the_journal(
        self, inventory: NetBoxInventory, netbox: FakeNetBox
    ) -> None:
        inventory.assign_dns_name(IP("10.20.1.10"), "billing.internal.example.com", note="CHG 1")
        inventory.assign_dns_name(IP("10.20.1.10"), "billing.internal.example.com", note="CHG 1")

        assert netbox.ips[1]["dns_name"] == "billing.internal.example.com"
        assert netbox.writes() == [
            "PATCH /api/ipam/ip-addresses/1/",
            "POST /api/extras/journal-entries/",
        ]  # the second call found everything in place
        assert netbox.journal[0]["assigned_object_type"] == "ipam.ipaddress"

    def test_naming_an_unknown_address_creates_it_with_the_prefix_mask(
        self, inventory: NetBoxInventory, netbox: FakeNetBox
    ) -> None:
        inventory.assign_dns_name(IP("10.20.1.77"), "new.internal.example.com", note="CHG 2")
        [created] = [ip for ip in netbox.ips.values() if ip["address"].startswith("10.20.1.77")]
        assert created["address"] == "10.20.1.77/24"
        assert created["dns_name"] == "new.internal.example.com"

    def test_an_address_outside_every_prefix_gets_a_host_mask(
        self, inventory: NetBoxInventory, netbox: FakeNetBox
    ) -> None:
        inventory.assign_dns_name(IP("172.16.0.1"), "x.internal.example.com", note="CHG 3")
        assert any(ip["address"] == "172.16.0.1/32" for ip in netbox.ips.values())

    def test_releasing_a_name_only_clears_that_name(
        self, inventory: NetBoxInventory, netbox: FakeNetBox
    ) -> None:
        inventory.release_dns_name(IP("10.20.1.20"), "other.internal.example.com", note="CHG 4")
        assert netbox.ips[2]["dns_name"] == "api.internal.example.com"

        inventory.release_dns_name(IP("10.20.1.20"), "api.internal.example.com", note="CHG 4")
        assert netbox.ips[2]["dns_name"] == ""
        assert netbox.journal[-1]["comments"] == "CHG 4"

    def test_annotate_writes_each_note_once_and_ignores_unknown_addresses(
        self, inventory: NetBoxInventory, netbox: FakeNetBox
    ) -> None:
        inventory.annotate(IP("10.20.1.10"), "Backend added")
        inventory.annotate(IP("10.20.1.10"), "Backend added")
        inventory.annotate(IP("10.20.1.99"), "Backend added")
        assert [e["comments"] for e in netbox.journal] == ["Backend added"]


class TestErrors:
    @pytest.mark.parametrize("status", [429, 500, 503])
    def test_overload_and_server_errors_are_transient(
        self, inventory: NetBoxInventory, netbox: FakeNetBox, status: int
    ) -> None:
        netbox.fail = lambda _: httpx2.Response(status)
        with pytest.raises(InventoryError) as error:
            inventory.address(IP("10.20.1.10"))
        assert error.value.transient

    def test_timeouts_and_network_errors_are_transient(
        self, inventory: NetBoxInventory, netbox: FakeNetBox
    ) -> None:
        def timeout(request: httpx2.Request) -> httpx2.Response:
            raise httpx2.TimeoutException("read timeout", request=request)

        netbox.fail = timeout
        with pytest.raises(InventoryError, match="in time") as error:
            inventory.address(IP("10.20.1.10"))
        assert error.value.transient

        def refused(request: httpx2.Request) -> httpx2.Response:
            raise httpx2.ConnectError("connection refused", request=request)

        netbox.fail = refused
        with pytest.raises(InventoryError, match="unreachable") as error:
            inventory.address(IP("10.20.1.10"))
        assert error.value.transient

    def test_a_refused_token_is_permanent_and_says_what_to_do(
        self, inventory: NetBoxInventory, netbox: FakeNetBox
    ) -> None:
        netbox.fail = lambda _: httpx2.Response(403, json={"detail": "Invalid token"})
        with pytest.raises(InventoryError, match="restart the worker") as error:
            inventory.address(IP("10.20.1.10"))
        assert not error.value.transient

    def test_a_rejected_payload_is_permanent(
        self, inventory: NetBoxInventory, netbox: FakeNetBox
    ) -> None:
        netbox.fail = lambda r: (
            httpx2.Response(400, json={"dns_name": ["Invalid"]}) if r.method == "PATCH" else None
        )
        with pytest.raises(InventoryError, match="400") as error:
            inventory.assign_dns_name(IP("10.20.1.10"), "bad", note="x")
        assert not error.value.transient


@pytest.mark.parametrize(
    ("token", "header"),
    [("nbt_abc123.secret", "Bearer nbt_abc123.secret"), ("0123abcd", "Token 0123abcd")],
)
def test_v2_tokens_use_bearer_and_legacy_tokens_use_token(token: str, header: str) -> None:
    assert authorization(token) == header


def test_connect_sends_the_token_in_a_header_not_in_the_url() -> None:
    inventory = NetBoxInventory.connect("https://netbox.test/", "nbt_k.s", timeout_seconds=3)
    client = inventory._client
    assert client.headers["Authorization"] == "Bearer nbt_k.s"
    assert str(client.base_url) == "https://netbox.test"
