"""The OpenAPI contract (docs/api/openapi.yaml) is valid, consistent and matches the domain."""

from enum import StrEnum
from pathlib import Path
from typing import Any

import pytest
import yaml
from jsonschema import Draft202012Validator
from openapi_spec_validator import validate

from netops.domain.change_request.status import ChangeRequestStatus
from netops.domain.change_request.target import ChangeAction
from netops.domain.dns.record import DnsRecord, DnsRecordType
from netops.domain.firewall.rule import Direction, FirewallRule
from netops.domain.load_balancer.backend import LbBackend
from netops.domain.shared.network import Protocol

CONTRACT = Path(__file__).parents[2] / "docs" / "api" / "openapi.yaml"
HTTP_METHODS = {"get", "post", "put", "patch", "delete"}
PUBLIC_PATHS = {"/health/live", "/health/ready"}


@pytest.fixture(scope="module")
def spec() -> dict[str, Any]:
    loaded: dict[str, Any] = yaml.safe_load(CONTRACT.read_text())
    return loaded


def operations(spec: dict[str, Any]) -> list[tuple[str, str, dict[str, Any]]]:
    return [
        (path, method, op)
        for path, item in spec["paths"].items()
        for method, op in item.items()
        if method in HTTP_METHODS
    ]


def schema_validator(spec: dict[str, Any], name: str) -> Draft202012Validator:
    # The whole document is the root, so "#/components/schemas/..." references resolve.
    return Draft202012Validator({**spec, "$ref": f"#/components/schemas/{name}"})


def test_contract_is_a_valid_openapi_3_1_document(spec: dict[str, Any]) -> None:
    assert spec["openapi"].startswith("3.1")
    validate(spec)


def test_operations_have_a_unique_id_a_tag_and_a_summary(spec: dict[str, Any]) -> None:
    ids = [op["operationId"] for _, _, op in operations(spec)]
    assert len(ids) == len(set(ids))
    for path, method, op in operations(spec):
        assert op.get("tags"), f"{method.upper()} {path} has no tag"
        assert op.get("summary"), f"{method.upper()} {path} has no summary"


def test_everything_but_health_requires_an_api_key(spec: dict[str, Any]) -> None:
    assert spec["security"] == [{"apiKey": []}]
    for path, method, op in operations(spec):
        if path in PUBLIC_PATHS:
            assert op["security"] == [], f"{path} must be public for Kubernetes probes"
        else:
            assert "security" not in op, f"{method.upper()} {path} overrides authentication"
            assert "401" in op["responses"], f"{method.upper()} {path} does not document 401"


def test_errors_are_problem_details(spec: dict[str, Any]) -> None:
    shared = spec["components"]["responses"]
    for path, method, op in operations(spec):
        for code, response in op["responses"].items():
            if int(code) < 400:
                continue
            if "$ref" in response:
                response = shared[response["$ref"].rsplit("/", 1)[-1]]
            assert list(response["content"]) == ["application/problem+json"], (
                f"{method.upper()} {path} {code} is not application/problem+json"
            )


def test_request_examples_match_their_schema(spec: dict[str, Any]) -> None:
    body = spec["paths"]["/api/v1/change-requests"]["post"]["requestBody"]
    validator = schema_validator(spec, "ChangeRequestCreate")
    examples = body["content"]["application/json"]["examples"]
    assert examples
    for example in examples.values():
        validator.validate(example["value"])


def test_unknown_fields_and_unknown_kinds_are_rejected(spec: dict[str, Any]) -> None:
    validator = schema_validator(spec, "ChangeRequestCreate")
    target: dict[str, Any] = {
        "kind": "lb_backend",
        "target_group": "billing-tg",
        "address": "10.0.0.1",
        "port": 80,
    }
    base: dict[str, Any] = {
        "action": "create",
        "justification": "A valid justification",
        "target": target,
    }
    assert validator.is_valid(base)
    assert not validator.is_valid({**base, "requester": "mallory"})  # identity comes from the key
    assert not validator.is_valid({**base, "target": {**target, "kind": "vpn"}})


@pytest.mark.parametrize(
    ("schema_path", "domain_enum"),
    [
        (("ChangeRequestStatus",), ChangeRequestStatus),
        (("ChangeAction",), ChangeAction),
        (("FirewallRule", "direction"), Direction),
        (("FirewallRule", "protocol"), Protocol),
        (("DnsRecord", "type"), DnsRecordType),
    ],
)
def test_enums_match_the_domain(
    spec: dict[str, Any], schema_path: tuple[str, ...], domain_enum: type[StrEnum]
) -> None:
    schema = spec["components"]["schemas"][schema_path[0]]
    if len(schema_path) == 2:
        schema = schema["properties"][schema_path[1]]
    assert schema["enum"] == [member.value for member in domain_enum]


def test_workflow_stages_match_the_workflow(spec: dict[str, Any]) -> None:
    from netops.workflows.network_change import Stage

    stages = spec["components"]["schemas"]["WorkflowProgress"]["properties"]["stage"]["enum"]
    assert stages == [stage.value for stage in Stage]


def test_target_kinds_match_the_domain(spec: dict[str, Any]) -> None:
    schemas = spec["components"]["schemas"]
    domain_kinds = [FirewallRule.KIND, DnsRecord.KIND, LbBackend.KIND]
    assert schemas["TargetKind"]["enum"] == domain_kinds
    assert list(schemas["Target"]["discriminator"]["mapping"]) == domain_kinds
