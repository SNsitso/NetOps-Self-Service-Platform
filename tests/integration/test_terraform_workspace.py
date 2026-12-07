"""The configuration generated for each kind of change is valid for the real terraform binary
and the real modules (init without backend + validate: no cloud account needed)."""

import shutil
import subprocess
from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

import pytest

from netops.domain.change_request.change_request import ChangeRequest
from netops.domain.change_request.target import ChangeAction, ChangeTarget
from netops.domain.dns.record import DnsRecord, DnsRecordType
from netops.domain.firewall.rule import Direction, FirewallRule
from netops.domain.load_balancer.backend import LbBackend
from netops.domain.shared.network import Cidr, PortRange, Protocol
from netops.infrastructure.provisioning.terraform import StateBackend, WorkspaceSettings
from netops.infrastructure.provisioning.terraform.runner import environment
from netops.infrastructure.provisioning.terraform.workspace import write_workspace

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(shutil.which("terraform") is None, reason="terraform is not installed"),
]

ROOT = Path(__file__).parents[2]


@pytest.mark.parametrize(
    "target",
    [
        FirewallRule(
            security_group="billing-api",
            direction=Direction.EGRESS,
            protocol=Protocol.UDP,
            ports=PortRange.parse("53"),
            peer=Cidr.parse("fd00::/64"),
            description='${file("/etc/passwd")}',
        ),
        DnsRecord(
            zone="internal.example.com", name="billing", type=DnsRecordType.A, value="10.0.0.9"
        ),
        LbBackend.of("billing-tg", "10.20.0.5", 8080),
    ],
    ids=lambda target: str(target.KIND),
)
def test_generated_workspace_is_valid_terraform(tmp_path: Path, target: ChangeTarget) -> None:
    cr = ChangeRequest.submit(
        id=uuid4(),
        requester="alice",
        action=ChangeAction.CREATE,
        target=target,
        justification="Validate the generated workspace",
        at=datetime.now(UTC),
    )
    settings = WorkspaceSettings(
        modules_dir=ROOT / "infra" / "terraform" / "modules",
        lock_file=ROOT / "infra" / "terraform" / "envs" / "sandbox" / ".terraform.lock.hcl",
        aws_region="us-east-1",
        state=StateBackend(
            bucket="netops-sbx-tfstate",
            region="us-east-1",
            local_dir=tmp_path / "states",
            foundation_key="foundation/sandbox.tfstate",
            foundation_local_path=tmp_path / "foundation.tfstate",
        ),
    )
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    write_workspace(workspace, cr, settings)

    cache = Path.home() / ".terraform.d" / "plugin-cache"
    cache.mkdir(parents=True, exist_ok=True)
    env = environment(plugin_cache=cache)
    for args in (
        ["init", "-backend=false", "-input=false", "-no-color"],
        ["validate", "-no-color"],
    ):
        done = subprocess.run(
            ["terraform", *args],
            cwd=workspace,
            env=env,
            capture_output=True,
            text=True,
            timeout=300,
        )
        assert done.returncode == 0, done.stdout + done.stderr
