"""Demo data for a local NetBox, matching the sandbox foundation (vpc_cidr 10.20.0.0/16).

    make netbox-seed     # safe to run again: existing objects are left as they are

Reads NETOPS_NETBOX_URL and NETOPS_NETBOX_TOKEN (environment or .env).
"""

from __future__ import annotations

import sys

import httpx2

from netops.infrastructure.config import NetBoxSettings
from netops.infrastructure.inventory.netbox import authorization

# The VPC and its subnets (modules/vpc: public /20s first, private /20s from index 8)
PREFIXES = {
    "10.20.0.0/16": ("container", "Sandbox VPC"),
    "10.20.0.0/20": ("active", "Public subnet, zone a"),
    "10.20.16.0/20": ("active", "Public subnet, zone b"),
    "10.20.128.0/20": ("active", "Private subnet, zone a"),
    "10.20.144.0/20": ("active", "Private subnet, zone b"),
}
# Hosts in the private subnets: what change requests can point at
ADDRESSES = {
    "10.20.128.10/20": ("active", "billing-app-1.internal.example.com", "Billing application"),
    "10.20.128.11/20": ("active", "", "Billing application, second node (no name yet)"),
    "10.20.144.10/20": ("active", "", "Billing API"),
    "10.20.144.50/20": ("reserved", "", "Reserved for the billing database migration"),
}


def main() -> int:
    settings = NetBoxSettings()
    if not settings.url or settings.token is None:
        print("Set NETOPS_NETBOX_URL and NETOPS_NETBOX_TOKEN first (see .env.example).")
        return 1
    with httpx2.Client(
        base_url=settings.url.rstrip("/"),
        headers={"Authorization": authorization(settings.token.get_secret_value())},
        timeout=settings.timeout_seconds,
    ) as client:
        for prefix, (status, description) in PREFIXES.items():
            ensure(
                client,
                "/api/ipam/prefixes/",
                {"prefix": prefix},
                {
                    "prefix": prefix,
                    "status": status,
                    "description": description,
                },
            )
        for address, (status, dns_name, description) in ADDRESSES.items():
            ensure(
                client,
                "/api/ipam/ip-addresses/",
                {"address": address.split("/")[0]},
                {
                    "address": address,
                    "status": status,
                    "dns_name": dns_name,
                    "description": description,
                },
            )
    return 0


def ensure(
    client: httpx2.Client, path: str, lookup: dict[str, str], payload: dict[str, str]
) -> None:
    found = client.get(path, params={**lookup, "vrf_id": "null"})
    found.raise_for_status()
    label = next(iter(lookup.values()))
    if found.json()["count"]:
        print(f"  exists   {label}")
        return
    client.post(path, json=payload).raise_for_status()
    print(f"  created  {label}")


if __name__ == "__main__":
    sys.exit(main())
