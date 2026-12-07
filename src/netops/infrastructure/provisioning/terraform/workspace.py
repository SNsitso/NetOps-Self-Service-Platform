"""What Terraform runs for one change request: a small root module, generated as JSON.

The values of the request never appear in the generated configuration: they go to a
terraform.tfvars.json file, where Terraform reads them as plain values. In *.tf.json files,
strings are templates: a justification or description containing "${...}" would be
evaluated. Values are data, never code.
"""

from __future__ import annotations

import hashlib
import json
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from netops.domain.change_request.change_request import ChangeRequest
from netops.domain.change_request.target import ChangeTarget
from netops.domain.dns.record import DnsRecord
from netops.domain.firewall.rule import FirewallRule
from netops.domain.load_balancer.backend import LbBackend


@dataclass(frozen=True, slots=True)
class StateBackend:
    """Where states live: an S3 bucket (with native locking), or a local folder (development)."""

    bucket: str | None
    region: str
    local_dir: Path
    foundation_key: str
    foundation_local_path: Path

    def config(self, key: str) -> tuple[str, dict[str, Any]]:
        if self.bucket:
            return "s3", {
                "bucket": self.bucket,
                "key": key,
                "region": self.region,
                "encrypt": True,
                "use_lockfile": True,  # S3 native locking (Terraform 1.10+), no DynamoDB table
            }
        return "local", {"path": str((self.local_dir / key).resolve())}

    def foundation(self) -> tuple[str, dict[str, Any]]:
        if self.bucket:
            return "s3", {"bucket": self.bucket, "key": self.foundation_key, "region": self.region}
        return "local", {"path": str(self.foundation_local_path.resolve())}


@dataclass(frozen=True, slots=True)
class WorkspaceSettings:
    modules_dir: Path
    lock_file: Path | None
    aws_region: str
    state: StateBackend


@dataclass(frozen=True, slots=True)
class ChangeModule:
    """The module of one kind of change, its values, and the foundation name it relies on."""

    source: str  # module directory name
    values: dict[str, Any]
    lookup: tuple[str, str, str]  # (module input, foundation output, variable holding the name)
    what: str  # for error messages: "security group", "DNS zone"...


def change_module(target: ChangeTarget, change_request_id: str) -> ChangeModule:
    match target:
        case FirewallRule():
            return ChangeModule(
                source="firewall_rule",
                values={
                    "security_group": target.security_group,
                    "direction": target.direction.value,
                    "protocol": target.protocol.value,
                    "from_port": target.ports.first.number if target.ports else None,
                    "to_port": target.ports.last.number if target.ports else None,
                    "peer_cidr": str(target.peer),
                    "description": (target.description or f"change-request {change_request_id}"),
                },
                lookup=("security_group_id", "security_group_ids", "security_group"),
                what="security group",
            )
        case DnsRecord():
            return ChangeModule(
                source="dns_record",
                values={
                    "zone": target.zone,
                    "fqdn": target.fqdn,
                    "type": target.type.value,
                    "value": target.value,
                    "ttl": target.ttl,
                },
                lookup=("zone_id", "dns_zone_ids", "zone"),
                what="DNS zone",
            )
        case LbBackend():
            return ChangeModule(
                source="lb_backend",
                values={
                    "target_group": target.target_group,
                    "address": str(target.address),
                    "port": target.port.number,
                },
                lookup=("target_group_arn", "target_group_arns", "target_group"),
                what="target group",
            )


def state_key(change_request: ChangeRequest) -> str:
    """One state per managed resource (ADR-0010): creating, deleting and rolling back the same
    rule, record or backend always work on the same state."""
    resource = "/".join(str(part) for part in change_request.target.resource_key)
    digest = hashlib.sha256(resource.encode()).hexdigest()[:32]
    return f"changes/{change_request.kind}/{digest}.tfstate"


def write_workspace(
    directory: Path, change_request: ChangeRequest, settings: WorkspaceSettings
) -> None:
    module = change_module(change_request.target, str(change_request.id))
    module_input, foundation_output, name_variable = module.lookup
    backend_type, backend_config = settings.state.config(state_key(change_request))
    foundation_type, foundation_config = settings.state.foundation()
    source = os.path.relpath(settings.modules_dir.resolve() / module.source, directory.resolve())

    variables = {
        name: {
            "type": "number" if name in {"from_port", "to_port", "ttl", "port"} else "string",
            "nullable": value is None,
        }
        for name, value in module.values.items()
    }
    inputs: dict[str, Any] = {
        name: f"${{var.{name}}}" for name in module.values if name != name_variable
    }
    inputs[module_input] = (
        f'${{lookup(local.foundation.{foundation_output}, var.{name_variable}, "")}}'
    )
    inputs["source"] = source if source.startswith("..") else f"./{source}"

    config = {
        "terraform": {
            "required_version": ">= 1.14",
            "required_providers": {"aws": {"source": "hashicorp/aws", "version": "~> 6.0"}},
            "backend": {backend_type: backend_config},
        },
        "provider": {
            "aws": {
                "region": settings.aws_region,
                "default_tags": {
                    "tags": {
                        "Project": "netops-self-service",
                        "ManagedBy": "netops-platform",
                        "ChangeRequest": str(change_request.id),
                    }
                },
            }
        },
        "variable": variables,
        "data": {
            "terraform_remote_state": {
                "foundation": {
                    "backend": foundation_type,
                    "config": foundation_config,
                    # Checked while planning, without adding any resource to the plan.
                    "lifecycle": {
                        "postcondition": [
                            {
                                "condition": (
                                    f"${{contains(keys(self.outputs.{foundation_output}), "
                                    f"var.{name_variable})}}"
                                ),
                                "error_message": (
                                    f'The {module.what} "${{var.{name_variable}}}" is not '
                                    "managed by the platform."
                                ),
                            }
                        ]
                    },
                }
            }
        },
        "locals": {"foundation": "${data.terraform_remote_state.foundation.outputs}"},
        "module": {"change": inputs},
    }
    (directory / "main.tf.json").write_text(json.dumps(config, indent=2))
    (directory / "terraform.tfvars.json").write_text(json.dumps(module.values, indent=2))
    if settings.lock_file and settings.lock_file.is_file():
        # Same provider version as the reviewed environment, checked against its hashes.
        (directory / ".terraform.lock.hcl").write_text(settings.lock_file.read_text())
