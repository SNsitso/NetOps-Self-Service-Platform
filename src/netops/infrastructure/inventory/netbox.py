"""NetBox adapter of the NetworkInventory port (ADR-0011), over the NetBox REST API.

Only the global table is used (no VRF): enough for one VPC per environment. Every write
checks the current value first, so running it twice changes nothing the second time.
"""

from __future__ import annotations

from ipaddress import ip_interface, ip_network
from typing import Any

import httpx2

from netops.application.errors import InventoryError
from netops.application.ports import InventoryAddress
from netops.domain.shared.network import IPAddress, IPNetwork

IP_ADDRESSES = "/api/ipam/ip-addresses/"
PREFIXES = "/api/ipam/prefixes/"
JOURNAL = "/api/extras/journal-entries/"
PAGE = 100  # more matches than this for one address or one name would be a modelling error


def authorization(token: str) -> str:
    """v2 tokens (NetBox 4.5+) start with nbt_ and use Bearer; legacy v1 tokens use Token."""
    return f"Bearer {token}" if token.startswith("nbt_") else f"Token {token}"


class NetBoxInventory:
    def __init__(self, client: httpx2.Client) -> None:
        self._client = client

    @classmethod
    def connect(
        cls, url: str, token: str, *, timeout_seconds: float = 10.0, verify_tls: bool = True
    ) -> NetBoxInventory:
        return cls(
            httpx2.Client(
                base_url=url.rstrip("/"),
                headers={
                    "Authorization": authorization(token),
                    "Accept": "application/json",
                    "User-Agent": "netops-platform",
                },
                timeout=timeout_seconds,
                verify=verify_tls,
            )
        )

    # --- Reads ---

    def prefix_of(self, address: IPAddress) -> IPNetwork | None:
        prefixes = [
            ip_network(item["prefix"])
            for item in self._list(PREFIXES, contains=str(address), vrf_id="null")
        ]
        return max(prefixes, key=lambda net: net.prefixlen, default=None)

    def address(self, address: IPAddress) -> InventoryAddress | None:
        found = self._find(address)
        return _to_address(found) if found else None

    def addresses_named(self, dns_name: str) -> list[InventoryAddress]:
        return [_to_address(item) for item in self._list(IP_ADDRESSES, dns_name=dns_name)]

    # --- Writes ---

    def assign_dns_name(self, address: IPAddress, dns_name: str, *, note: str) -> None:
        found = self._find(address)
        if found is None:
            # NetBox convention: an address carries the mask of the network it lives in.
            prefix = self.prefix_of(address)
            length = prefix.prefixlen if prefix else address.max_prefixlen
            created = self._send(
                "POST",
                IP_ADDRESSES,
                {
                    "address": f"{address}/{length}",
                    "status": "active",
                    "dns_name": dns_name,
                    "description": "Recorded by the NetOps platform",
                },
            )
            self._journal(created["id"], note)
        elif found.get("dns_name") != dns_name:
            self._send("PATCH", f"{IP_ADDRESSES}{found['id']}/", {"dns_name": dns_name})
            self._journal(found["id"], note)

    def release_dns_name(self, address: IPAddress, dns_name: str, *, note: str) -> None:
        found = self._find(address)
        if found is not None and found.get("dns_name") == dns_name:
            self._send("PATCH", f"{IP_ADDRESSES}{found['id']}/", {"dns_name": ""})
            self._journal(found["id"], note)

    def annotate(self, address: IPAddress, note: str) -> None:
        found = self._find(address)
        if found is not None:
            self._journal(found["id"], note)

    # --- Helpers ---

    def _find(self, address: IPAddress) -> dict[str, Any] | None:
        # The filter matches the host part whatever the mask (10.0.0.5 finds 10.0.0.5/24).
        items = self._list(IP_ADDRESSES, address=str(address), vrf_id="null")
        return items[0] if items else None

    def _journal(self, ip_id: int, note: str) -> None:
        """One journal entry per note: a retried activity does not write it twice."""
        existing = self._list(
            JOURNAL, assigned_object_type="ipam.ipaddress", assigned_object_id=str(ip_id)
        )
        if any(entry.get("comments") == note for entry in existing):
            return
        self._send(
            "POST",
            JOURNAL,
            {
                "assigned_object_type": "ipam.ipaddress",
                "assigned_object_id": ip_id,
                "kind": "info",
                "comments": note,
            },
        )

    def _list(self, path: str, **filters: str) -> list[dict[str, Any]]:
        body = self._request("GET", path, params={**filters, "limit": str(PAGE)})
        results: list[dict[str, Any]] = body["results"]
        return results

    def _send(self, method: str, path: str, payload: dict[str, Any]) -> dict[str, Any]:
        return self._request(method, path, json=payload)

    def _request(self, method: str, path: str, **kwargs: Any) -> dict[str, Any]:
        try:
            response = self._client.request(method, path, **kwargs)
        except httpx2.TimeoutException as exc:
            raise InventoryError(
                f"NetBox did not answer in time ({method} {path})", transient=True
            ) from exc
        except httpx2.TransportError as exc:
            raise InventoryError(f"NetBox is unreachable: {exc}", transient=True) from exc
        if response.status_code == 429 or response.status_code >= 500:  # throttled, overloaded
            raise InventoryError(
                f"NetBox answered {response.status_code} to {method} {path}", transient=True
            )
        if response.status_code in (401, 403):
            raise InventoryError(
                f"NetBox refused the API token ({response.status_code}): check NETOPS_NETBOX_TOKEN "
                "and its permissions, then restart the worker"
            )
        if response.status_code >= 400:
            raise InventoryError(
                f"NetBox rejected {method} {path} ({response.status_code}): {response.text[:300]}"
            )
        body: dict[str, Any] = response.json()
        return body


def _to_address(item: dict[str, Any]) -> InventoryAddress:
    status = item.get("status") or {}
    return InventoryAddress(
        address=ip_interface(item["address"]).ip,
        dns_name=item.get("dns_name") or "",
        status=status.get("value", "") if isinstance(status, dict) else str(status),
    )
