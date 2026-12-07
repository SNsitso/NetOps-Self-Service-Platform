"""DNS bounded context: a record in a zone."""

from __future__ import annotations

import re
from dataclasses import dataclass
from enum import StrEnum
from ipaddress import IPv4Address, IPv6Address
from typing import ClassVar

from netops.domain.errors import InvalidValueError

# RFC 1123 label: 1-63 letters, digits or hyphens, not starting or ending with a hyphen.
LABEL_PATTERN = re.compile(r"^(?!-)[a-z0-9-]{1,63}(?<!-)$")
FQDN_MAX_LENGTH = 253
APEX = "@"
MIN_TTL = 60
MAX_TTL = 86400


class DnsRecordType(StrEnum):
    A = "A"
    AAAA = "AAAA"
    CNAME = "CNAME"


def _normalise_name(value: str, *, field: str, min_labels: int = 1) -> str:
    """Lowercase, drop the trailing dot and check every label."""
    name = value.strip().lower().removesuffix(".")
    labels = name.split(".")
    if not name or len(labels) < min_labels or not all(LABEL_PATTERN.fullmatch(x) for x in labels):
        raise InvalidValueError(f"invalid {field} '{value}'")
    return name


@dataclass(frozen=True, slots=True)
class DnsRecord:
    """A DNS record `name` in `zone`, e.g. billing (A) in internal.example.com."""

    KIND: ClassVar[str] = "dns_record"

    zone: str
    name: str
    type: DnsRecordType
    value: str
    ttl: int = 300

    def __post_init__(self) -> None:
        zone = _normalise_name(self.zone, field="zone", min_labels=2)
        name = (
            APEX if self.name.strip() == APEX else _normalise_name(self.name, field="record name")
        )
        object.__setattr__(self, "zone", zone)
        object.__setattr__(self, "name", name)
        object.__setattr__(self, "value", self._normalise_value())

        if len(self.fqdn) > FQDN_MAX_LENGTH:
            raise InvalidValueError(
                f"record name '{self.fqdn}' is longer than {FQDN_MAX_LENGTH} characters"
            )
        if isinstance(self.ttl, bool) or not MIN_TTL <= self.ttl <= MAX_TTL:
            raise InvalidValueError(f"ttl must be between {MIN_TTL} and {MAX_TTL} seconds")

    def _normalise_value(self) -> str:
        raw = self.value.strip()
        try:
            match self.type:
                case DnsRecordType.A:
                    return str(IPv4Address(raw))
                case DnsRecordType.AAAA:
                    return str(IPv6Address(raw))
                case DnsRecordType.CNAME:
                    if _looks_like_ip(raw):
                        raise InvalidValueError("a CNAME must point to a host name")
                    return _normalise_name(raw, field="CNAME value", min_labels=2)
        except ValueError as exc:  # InvalidValueError is a ValueError too
            raise InvalidValueError(
                f"invalid value '{self.value}' for a {self.type} record: {exc}"
            ) from exc

    @property
    def is_apex(self) -> bool:
        return self.name == APEX

    @property
    def fqdn(self) -> str:
        return self.zone if self.is_apex else f"{self.name}.{self.zone}"

    @property
    def resource_key(self) -> tuple[str, ...]:
        return (self.fqdn, str(self.type))


def _looks_like_ip(value: str) -> bool:
    for parse in (IPv4Address, IPv6Address):
        try:
            parse(value)
        except ValueError:
            continue
        return True
    return False
