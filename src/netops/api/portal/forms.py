"""HTML form <-> API schema. The portal validates with the same Pydantic models as the REST
API, then the same domain value objects and policy: no rule is written twice."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field

from pydantic import ValidationError

from netops.api.schemas import ChangeRequestCreate
from netops.domain.change_request.target import ChangeAction, ChangeTarget
from netops.domain.errors import InvalidValueError

# The fields each kind of change accepts; anything else in the form is ignored.
TARGET_FIELDS: dict[str, tuple[str, ...]] = {
    "firewall_rule": ("security_group", "direction", "protocol", "ports", "peer", "description"),
    "dns_record": ("zone", "name", "type", "value", "ttl"),
    "lb_backend": ("target_group", "address", "port"),
}
GENERAL = "__all__"


@dataclass(frozen=True, slots=True)
class ChangeForm:
    """What the person typed, and what is wrong with it (field name -> message)."""

    values: dict[str, str]
    errors: dict[str, str] = field(default_factory=dict)
    action: ChangeAction | None = None
    target: ChangeTarget | None = None
    justification: str = ""


def parse_change_form(form: Mapping[str, object]) -> ChangeForm:
    values = {k: v.strip() for k, v in form.items() if isinstance(v, str) and k != "csrf_token"}
    kind = values.get("kind", "")
    if kind not in TARGET_FIELDS:
        return ChangeForm(values, {"kind": "choose a type of change"})
    # Empty optional fields are left out, so the schema defaults apply (TTL, description...).
    target = {"kind": kind} | {
        name: values[name] for name in TARGET_FIELDS[kind] if values.get(name)
    }
    payload = {
        "action": values.get("action", ""),
        "justification": values.get("justification", ""),
        "target": target,
    }
    try:
        body = ChangeRequestCreate.model_validate(payload)
    except ValidationError as exc:
        errors: dict[str, str] = {}
        for error in exc.errors():
            # ("target", "firewall_rule", "peer") -> "peer": the name of the form field.
            name = str(error["loc"][-1]) if error["loc"] else GENERAL
            errors.setdefault(name, error["msg"])
        return ChangeForm(values, errors)
    try:
        domain_target = body.target.to_domain()
    except InvalidValueError as exc:
        return ChangeForm(values, {GENERAL: str(exc)})
    return ChangeForm(
        values, action=body.action, target=domain_target, justification=body.justification
    )
