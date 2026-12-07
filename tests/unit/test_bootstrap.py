"""Composition root: which network adapter the worker uses."""

from pathlib import Path

from netops.bootstrap import build_provisioner
from netops.infrastructure.config import ProvisionerSettings, TerraformSettings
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
