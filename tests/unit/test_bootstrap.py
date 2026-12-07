"""Composition root: which network and inventory adapters the worker uses."""

from pathlib import Path

import pytest
from pydantic import SecretStr

from netops.bootstrap import build_inventory, build_provisioner
from netops.infrastructure.config import NetBoxSettings, ProvisionerSettings, TerraformSettings
from netops.infrastructure.inventory.netbox import NetBoxInventory
from netops.infrastructure.provisioning.fake import FakeNetworkProvisioner
from netops.infrastructure.provisioning.terraform import TerraformNetworkProvisioner


def test_the_fake_network_is_the_default() -> None:
    assert isinstance(build_provisioner(ProvisionerSettings()), FakeNetworkProvisioner)


def test_terraform_on_demand(tmp_path: Path) -> None:
    cache = tmp_path / "plugin-cache"
    provisioner = build_provisioner(
        ProvisionerSettings(provisioner="terraform"),
        TerraformSettings(plugin_cache_dir=cache, state_bucket="netops-sbx-tfstate"),
    )
    assert isinstance(provisioner, TerraformNetworkProvisioner)
    assert cache.is_dir()  # providers are downloaded once, not for every change


def test_no_netbox_url_means_no_inventory() -> None:
    assert build_inventory(NetBoxSettings(url=None)) is None


def test_netbox_when_configured() -> None:
    settings = NetBoxSettings(url="https://netbox.test", token=SecretStr("nbt_k.s"))
    assert isinstance(build_inventory(settings), NetBoxInventory)


def test_a_netbox_url_without_a_token_fails_at_start_up() -> None:
    with pytest.raises(ValueError, match="NETOPS_NETBOX_TOKEN"):
        build_inventory(NetBoxSettings(url="https://netbox.test", token=None))
