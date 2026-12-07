"""Terraform provisioner: generated workspace, command sequence, plan fingerprint, errors.

The terraform binary is replaced by a scripted stand-in; the generated configuration is
checked against the real binary in tests/integration/test_terraform_workspace.py.
"""

import json
from collections.abc import Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest

from netops.application.errors import ProvisioningError
from netops.domain.change_request.change_request import ChangeRequest
from netops.domain.change_request.target import ChangeAction, ChangeTarget
from netops.domain.dns.record import DnsRecord, DnsRecordType
from netops.domain.firewall.rule import Direction, FirewallRule
from netops.domain.load_balancer.backend import LbBackend
from netops.domain.shared.network import Cidr, PortRange, Protocol
from netops.infrastructure.provisioning.terraform import (
    StateBackend,
    TerraformNetworkProvisioner,
    WorkspaceSettings,
)
from netops.infrastructure.provisioning.terraform.runner import (
    Result,
    environment,
    subprocess_runner,
)
from netops.infrastructure.provisioning.terraform.workspace import state_key

T0 = datetime(2026, 12, 7, 9, 0, tzinfo=UTC)
RULE = FirewallRule(
    security_group="billing-api",
    direction=Direction.INGRESS,
    protocol=Protocol.TCP,
    ports=PortRange.parse("8000-8100"),
    peer=Cidr.parse("10.20.0.0/16"),
    description='${file("/etc/passwd")}',  # must stay a plain value
)
RECORD = DnsRecord(
    zone="internal.example.com", name="billing", type=DnsRecordType.A, value="10.0.0.9"
)
BACKEND = LbBackend.of("billing-tg", "10.20.0.5", 8080)
PLAN_JSON: dict[str, Any] = {
    "resource_changes": [
        {"address": "terraform_data.unrelated", "change": {"actions": ["no-op"], "after": {}}},
        {
            "address": "module.change.aws_route53_record.this",
            "change": {"actions": ["create"], "after": {"name": "billing.internal.example.com"}},
        },
    ]
}


class FakeTerraform:
    """Scripted terraform: exit codes per command, and a copy of the workspace it ran in."""

    def __init__(self) -> None:
        self.calls: list[list[str]] = []
        self.plan_codes: list[int] = [2]
        self.plan_json = PLAN_JSON
        self.failures: dict[str, Result] = {}
        self.files: dict[str, str] = {}
        self.directories: list[Path] = []

    def __call__(self, args: Sequence[str], cwd: Path) -> Result:
        self.calls.append(list(args))
        self.directories.append(cwd)
        command = args[0]
        if command == "init":
            self.files = {p.name: p.read_text() for p in cwd.iterdir() if p.is_file()}
        if command in self.failures:
            return self.failures[command]
        if command == "plan":
            return Result(self.plan_codes.pop(0) if self.plan_codes else 2, "", "")
        if command == "show" and "-json" in args:
            return Result(0, json.dumps(self.plan_json), "")
        if command == "show":
            return Result(0, "Terraform will perform the following actions:\n  + create\n", "")
        return Result(0, "", "")

    @property
    def commands(self) -> list[str]:
        return [" ".join(call) for call in self.calls]


def request(
    target: ChangeTarget = RECORD, action: ChangeAction = ChangeAction.CREATE
) -> ChangeRequest:
    return ChangeRequest.submit(
        id=uuid4(),
        requester="alice",
        action=action,
        target=target,
        justification="A change for the Terraform tests",
        at=T0,
    )


def settings(tmp_path: Path, *, bucket: str | None = "netops-sbx-tfstate") -> WorkspaceSettings:
    lock = tmp_path / "env.lock.hcl"
    lock.write_text('provider "registry.terraform.io/hashicorp/aws" {}\n')
    return WorkspaceSettings(
        modules_dir=Path("infra/terraform/modules"),
        lock_file=lock,
        aws_region="eu-west-3",
        state=StateBackend(
            bucket=bucket,
            region="eu-west-1",
            local_dir=tmp_path / "states",
            foundation_key="foundation/sandbox.tfstate",
            foundation_local_path=tmp_path / "foundation.tfstate",
        ),
    )


@pytest.fixture
def terraform() -> FakeTerraform:
    return FakeTerraform()


@pytest.fixture
def provisioner(tmp_path: Path, terraform: FakeTerraform) -> TerraformNetworkProvisioner:
    work = tmp_path / "work"
    work.mkdir()
    return TerraformNetworkProvisioner(settings(tmp_path), terraform, work_dir=work)


def planned(provisioner: TerraformNetworkProvisioner, cr: ChangeRequest) -> ChangeRequest:
    cr.validate(at=T0)
    cr.mark_planned(plan=provisioner.plan(cr), at=T0)
    return cr


class TestWorkspace:
    def test_values_go_to_the_variables_file_never_into_the_configuration(
        self, provisioner: TerraformNetworkProvisioner, terraform: FakeTerraform
    ) -> None:
        provisioner.plan(request(RULE))

        values = json.loads(terraform.files["terraform.tfvars.json"])
        assert values == {
            "security_group": "billing-api",
            "direction": "ingress",
            "protocol": "tcp",
            "from_port": 8000,
            "to_port": 8100,
            "peer_cidr": "10.20.0.0/16",
            "description": '${file("/etc/passwd")}',
        }
        assert "/etc/passwd" not in terraform.files["main.tf.json"]
        assert "10.20.0.0/16" not in terraform.files["main.tf.json"]

    def test_the_module_reads_the_foundation_by_name(
        self, provisioner: TerraformNetworkProvisioner, terraform: FakeTerraform
    ) -> None:
        provisioner.plan(request(RULE))

        config = json.loads(terraform.files["main.tf.json"])
        module = config["module"]["change"]
        assert module["source"].endswith("infra/terraform/modules/firewall_rule")
        assert module["source"].startswith("../")
        assert module["security_group_id"] == (
            '${lookup(local.foundation.security_group_ids, var.security_group, "")}'
        )
        assert module["peer_cidr"] == "${var.peer_cidr}"
        assert "security_group" not in module
        check = config["data"]["terraform_remote_state"]["foundation"]["lifecycle"]
        assert "not managed by the platform" in check["postcondition"][0]["error_message"]
        assert config["variable"]["from_port"] == {"type": "number", "nullable": False}

    @pytest.mark.parametrize(
        ("target", "lookup"),
        [
            (RECORD, ("zone_id", "dns_zone_ids", "zone")),
            (BACKEND, ("target_group_arn", "target_group_arns", "target_group")),
        ],
    )
    def test_dns_and_load_balancer_lookups(
        self,
        provisioner: TerraformNetworkProvisioner,
        terraform: FakeTerraform,
        target: ChangeTarget,
        lookup: tuple[str, str, str],
    ) -> None:
        provisioner.plan(request(target))

        module = json.loads(terraform.files["main.tf.json"])["module"]["change"]
        attribute, output, variable = lookup
        assert module[attribute] == f'${{lookup(local.foundation.{output}, var.{variable}, "")}}'

    def test_icmp_rules_have_no_ports(
        self, provisioner: TerraformNetworkProvisioner, terraform: FakeTerraform
    ) -> None:
        icmp = FirewallRule(
            security_group="billing-api",
            direction=Direction.INGRESS,
            protocol=Protocol.ICMP,
            ports=None,
            peer=Cidr.parse("10.20.0.0/16"),
        )
        cr = request(icmp)
        provisioner.plan(cr)

        values = json.loads(terraform.files["terraform.tfvars.json"])
        assert values["from_port"] is None and values["to_port"] is None
        assert values["description"] == f"change-request {cr.id}"
        config = json.loads(terraform.files["main.tf.json"])
        assert config["variable"]["from_port"] == {"type": "number", "nullable": True}

    def test_state_in_s3_with_native_locking(
        self, provisioner: TerraformNetworkProvisioner, terraform: FakeTerraform
    ) -> None:
        cr = request()
        provisioner.plan(cr)

        config = json.loads(terraform.files["main.tf.json"])
        assert config["terraform"]["backend"] == {
            "s3": {
                "bucket": "netops-sbx-tfstate",
                "key": state_key(cr),
                "region": "eu-west-1",
                "encrypt": True,
                "use_lockfile": True,
            }
        }
        foundation = config["data"]["terraform_remote_state"]["foundation"]
        assert foundation["backend"] == "s3"
        assert foundation["config"]["key"] == "foundation/sandbox.tfstate"
        assert config["provider"]["aws"]["region"] == "eu-west-3"
        tags = config["provider"]["aws"]["default_tags"]["tags"]
        assert tags["ChangeRequest"] == str(cr.id)
        assert terraform.files[".terraform.lock.hcl"].startswith('provider "registry')

    def test_local_state_for_development(self, tmp_path: Path, terraform: FakeTerraform) -> None:
        provisioner = TerraformNetworkProvisioner(settings(tmp_path, bucket=None), terraform)
        cr = request()
        provisioner.plan(cr)

        config = json.loads(terraform.files["main.tf.json"])
        assert config["terraform"]["backend"] == {
            "local": {"path": str((tmp_path / "states" / state_key(cr)).resolve())}
        }
        foundation = config["data"]["terraform_remote_state"]["foundation"]
        assert foundation == foundation | {
            "backend": "local",
            "config": {"path": str((tmp_path / "foundation.tfstate").resolve())},
        }

    def test_one_state_per_resource(self) -> None:
        created = request(BACKEND)
        deleted = request(BACKEND, ChangeAction.DELETE)
        other = request(LbBackend.of("billing-tg", "10.20.0.6", 8080))

        assert state_key(created) == state_key(deleted)
        assert state_key(created) != state_key(other)
        assert state_key(created).startswith("changes/lb_backend/")

    def test_the_workspace_is_private_and_removed(
        self, provisioner: TerraformNetworkProvisioner, terraform: FakeTerraform
    ) -> None:
        terraform.failures["plan"] = Result(1, "", "Error: boom")
        with pytest.raises(ProvisioningError):
            provisioner.plan(request())

        directory = terraform.directories[0]
        assert not directory.exists()
        assert terraform.files  # it existed while terraform ran


class TestPlan:
    def test_plan_shows_the_changes_and_their_fingerprint(
        self, provisioner: TerraformNetworkProvisioner, terraform: FakeTerraform
    ) -> None:
        plan = provisioner.plan(request())

        assert terraform.commands == [
            "init -input=false -no-color",
            "plan -input=false -no-color -detailed-exitcode -out=tfplan",
            "show -no-color tfplan",
            "show -json tfplan",
        ]
        assert plan.startswith("Terraform will perform the following actions:")
        assert plan.splitlines()[-1].startswith("Plan fingerprint: sha256:")
        assert len(plan.splitlines()[-1].removeprefix("Plan fingerprint: sha256:")) == 64

    def test_a_delete_plans_a_destroy(
        self, provisioner: TerraformNetworkProvisioner, terraform: FakeTerraform
    ) -> None:
        provisioner.plan(request(action=ChangeAction.DELETE))
        assert terraform.calls[1][-1] == "-destroy"

    @pytest.mark.parametrize(
        ("action", "message"),
        [
            (ChangeAction.CREATE, "already exists as requested"),
            (ChangeAction.DELETE, "not managed by the platform"),
        ],
    )
    def test_nothing_to_do_is_refused(
        self,
        provisioner: TerraformNetworkProvisioner,
        terraform: FakeTerraform,
        action: ChangeAction,
        message: str,
    ) -> None:
        terraform.plan_codes = [0]
        with pytest.raises(ProvisioningError, match=message) as refused:
            provisioner.plan(request(action=action))
        assert not refused.value.transient

    def test_the_fingerprint_ignores_no_op_resources(
        self, provisioner: TerraformNetworkProvisioner, terraform: FakeTerraform
    ) -> None:
        first = provisioner.plan(request())
        terraform.plan_json = {"resource_changes": PLAN_JSON["resource_changes"][1:]}
        assert provisioner.plan(request()).splitlines()[-1] == first.splitlines()[-1]


class TestApply:
    def test_the_approved_plan_is_applied(
        self, provisioner: TerraformNetworkProvisioner, terraform: FakeTerraform
    ) -> None:
        cr = planned(provisioner, request())
        terraform.calls.clear()

        provisioner.apply(cr)

        assert terraform.commands[-2:] == [
            "show -json tfplan",
            "apply -input=false -no-color tfplan",
        ]

    def test_a_plan_that_changed_since_the_approval_is_not_applied(
        self, provisioner: TerraformNetworkProvisioner, terraform: FakeTerraform
    ) -> None:
        cr = planned(provisioner, request())
        terraform.plan_json = {
            "resource_changes": [
                {
                    "address": "module.change.aws_route53_record.this",
                    "change": {"actions": ["delete", "create"], "after": {"name": "other"}},
                }
            ]
        }

        with pytest.raises(ProvisioningError, match="changed since the plan was approved") as err:
            provisioner.apply(cr)
        assert not err.value.transient
        assert not any(call[0] == "apply" for call in terraform.calls)

    def test_a_retry_after_a_successful_apply_does_nothing(
        self, provisioner: TerraformNetworkProvisioner, terraform: FakeTerraform
    ) -> None:
        cr = planned(provisioner, request())
        terraform.plan_codes = [0]

        provisioner.apply(cr)

        assert not any(call[0] == "apply" for call in terraform.calls)

    def test_a_plan_without_fingerprint_is_never_applied(
        self, provisioner: TerraformNetworkProvisioner, terraform: FakeTerraform
    ) -> None:
        cr = request()
        cr.validate(at=T0)
        cr.mark_planned(plan="Plan: 1 to add, 0 to change, 0 to destroy.", at=T0)

        with pytest.raises(ProvisioningError, match="no fingerprint"):
            provisioner.apply(cr)
        assert terraform.calls == []


class TestVerifyAndRollback:
    @pytest.mark.parametrize(("code", "verified"), [(0, True), (2, False)])
    def test_verify_checks_that_nothing_is_left_to_do(
        self,
        provisioner: TerraformNetworkProvisioner,
        terraform: FakeTerraform,
        code: int,
        verified: bool,
    ) -> None:
        terraform.plan_codes = [code]
        assert provisioner.verify(request()) is verified

    def test_verifying_a_delete_checks_the_resource_is_gone(
        self, provisioner: TerraformNetworkProvisioner, terraform: FakeTerraform
    ) -> None:
        terraform.plan_codes = [0]
        assert provisioner.verify(request(action=ChangeAction.DELETE))
        assert terraform.calls[1][-1] == "-destroy"

    @pytest.mark.parametrize(
        ("action", "destroy"), [(ChangeAction.CREATE, True), (ChangeAction.DELETE, False)]
    )
    def test_rollback_undoes_the_change(
        self,
        provisioner: TerraformNetworkProvisioner,
        terraform: FakeTerraform,
        action: ChangeAction,
        destroy: bool,
    ) -> None:
        provisioner.rollback(request(action=action))

        plan = terraform.calls[1]
        assert ("-destroy" in plan) is destroy
        assert terraform.calls[-1][0] == "apply"

    def test_nothing_to_roll_back(
        self, provisioner: TerraformNetworkProvisioner, terraform: FakeTerraform
    ) -> None:
        terraform.plan_codes = [0]
        provisioner.rollback(request())
        assert terraform.calls[-1][0] == "plan"


class TestErrors:
    @pytest.mark.parametrize(
        "stderr",
        [
            "Error: creating rule: RequestLimitExceeded: Request limit exceeded.",
            "Error: Error acquiring the state lock\n\nLock Info: ...",
            "Error: reading state: dial tcp: i/o timeout",
        ],
    )
    def test_transient_errors_are_retried(
        self, provisioner: TerraformNetworkProvisioner, terraform: FakeTerraform, stderr: str
    ) -> None:
        terraform.failures["init"] = Result(1, "", stderr)
        with pytest.raises(ProvisioningError) as err:
            provisioner.plan(request())
        assert err.value.transient

    def test_permanent_errors_carry_terraform_s_explanation(
        self, provisioner: TerraformNetworkProvisioner, terraform: FakeTerraform
    ) -> None:
        stderr = (
            "Planning...\n\nError: Resource postcondition failed\n\n"
            '  The DNS zone "example.org" is not managed by the platform.\n'
        )
        terraform.failures["plan"] = Result(1, "", stderr)

        with pytest.raises(ProvisioningError) as err:
            provisioner.plan(request())
        assert not err.value.transient
        assert str(err.value) == (
            "terraform plan failed: Error: Resource postcondition failed The DNS zone "
            '"example.org" is not managed by the platform.'
        )

    def test_refused_credentials_say_what_to_do(
        self, provisioner: TerraformNetworkProvisioner, terraform: FakeTerraform
    ) -> None:
        terraform.failures["plan"] = Result(
            1, "", "Error: validating provider credentials: ExpiredToken: token expired"
        )
        with pytest.raises(ProvisioningError, match="refresh them and restart the worker") as err:
            provisioner.plan(request())
        assert not err.value.transient

    def test_a_failed_apply_is_reported(
        self, provisioner: TerraformNetworkProvisioner, terraform: FakeTerraform
    ) -> None:
        cr = planned(provisioner, request())
        terraform.failures["apply"] = Result(1, "", "Error: InvalidPermission.Duplicate")

        with pytest.raises(ProvisioningError, match="terraform apply failed"):
            provisioner.apply(cr)


class TestRunner:
    def test_terraform_never_sees_the_platform_s_secrets(self) -> None:
        env = environment(
            {
                "PATH": "/usr/bin",
                "AWS_SESSION_TOKEN": "aws-token",
                "TF_LOG": "INFO",
                "NETOPS_DB_PASSWORD": "db-secret",
                "GITHUB_TOKEN": "gh-secret",
            },
            plugin_cache=Path("/cache"),
        )
        assert env["AWS_SESSION_TOKEN"] == "aws-token"
        assert env["TF_IN_AUTOMATION"] == "1"
        assert env["TF_PLUGIN_CACHE_DIR"] == "/cache"
        assert "NETOPS_DB_PASSWORD" not in env
        assert "GITHUB_TOKEN" not in env

    def test_runs_a_binary_without_a_shell(self, tmp_path: Path) -> None:
        run = subprocess_runner("echo", timeout_seconds=5, env=environment())
        result = run(["hello; rm -rf /"], tmp_path)
        assert result == Result(0, "hello; rm -rf /\n", "")

    def test_a_missing_binary_is_a_permanent_error(self, tmp_path: Path) -> None:
        run = subprocess_runner("terraform-not-installed", timeout_seconds=5, env={})
        with pytest.raises(ProvisioningError, match="not found") as err:
            run(["init"], tmp_path)
        assert not err.value.transient

    def test_a_hung_command_times_out_and_is_retried(self, tmp_path: Path) -> None:
        run = subprocess_runner("sleep", timeout_seconds=0.2, env=environment())
        with pytest.raises(ProvisioningError, match="timed out") as err:
            run(["5"], tmp_path)
        assert err.value.transient
