"""The NetBox adapter against a real NetBox (opt-in: it writes to the NetBox it is given).

    make netbox-up
    NETOPS_NETBOX_TEST_URL=http://localhost:8081 NETOPS_NETBOX_TEST_TOKEN=nbt_... \
        uv run pytest tests/integration/test_netbox_inventory.py

Works in TEST-NET-2 (198.51.100.0/24, reserved for documentation) and deletes what it created.
"""

import os
from collections.abc import Iterator
from ipaddress import ip_address, ip_network

import httpx2
import pytest

from netops.application.ports import InventoryAddress
from netops.infrastructure.inventory.netbox import NetBoxInventory, authorization

URL = os.environ.get("NETOPS_NETBOX_TEST_URL", "")
TOKEN = os.environ.get("NETOPS_NETBOX_TEST_TOKEN", "")

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(not (URL and TOKEN), reason="set NETOPS_NETBOX_TEST_URL and _TOKEN"),
]

PREFIX = "198.51.100.0/24"
HOST = ip_address("198.51.100.10")
NAME = "it-test.internal.example.com"


@pytest.fixture
def admin() -> Iterator[httpx2.Client]:
    with httpx2.Client(base_url=URL, headers={"Authorization": authorization(TOKEN)}) as client:
        yield client


@pytest.fixture
def netbox(admin: httpx2.Client) -> Iterator[NetBoxInventory]:
    def cleanup() -> None:
        for path, lookup in (
            ("/api/ipam/ip-addresses/", {"parent": PREFIX}),
            ("/api/ipam/prefixes/", {"prefix": PREFIX}),
        ):
            for item in admin.get(path, params=lookup).json()["results"]:
                admin.delete(f"{path}{item['id']}/").raise_for_status()

    cleanup()
    admin.post(
        "/api/ipam/prefixes/", json={"prefix": PREFIX, "status": "active"}
    ).raise_for_status()
    yield NetBoxInventory.connect(URL, TOKEN)
    cleanup()


def test_the_whole_life_of_a_name(netbox: NetBoxInventory, admin: httpx2.Client) -> None:
    assert netbox.prefix_of(HOST) == ip_network(PREFIX)
    assert netbox.address(HOST) is None

    netbox.assign_dns_name(HOST, NAME, note="created by the integration test")
    netbox.assign_dns_name(HOST, NAME, note="created by the integration test")  # idempotent
    assert netbox.address(HOST) == InventoryAddress(HOST, NAME, "active")
    assert netbox.addresses_named(NAME) == [InventoryAddress(HOST, NAME, "active")]

    [created] = admin.get("/api/ipam/ip-addresses/", params={"address": str(HOST)}).json()[
        "results"
    ]
    assert created["address"] == "198.51.100.10/24"  # the mask of its prefix
    journal = admin.get(
        "/api/extras/journal-entries/",
        params={"assigned_object_type": "ipam.ipaddress", "assigned_object_id": created["id"]},
    ).json()["results"]
    assert [entry["comments"] for entry in journal] == ["created by the integration test"]

    netbox.annotate(HOST, "backend added")
    netbox.release_dns_name(HOST, NAME, note="released by the integration test")
    assert netbox.address(HOST) == InventoryAddress(HOST, "", "active")
