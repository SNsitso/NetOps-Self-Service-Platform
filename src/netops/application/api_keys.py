"""Personal API keys: issue, revoke and authenticate.

A key looks like `nsp_<key_id>_<secret>`. The key id is public and is used to find the key;
the secret (256 random bits) is shown once at creation and never stored: only its SHA-256
digest is. A fast hash is enough because the secret is random and long, unlike a password
(no dictionary to try, 2^256 possibilities).
"""

from __future__ import annotations

import hashlib
import hmac
import re
import secrets
from dataclasses import dataclass
from datetime import datetime
from typing import Protocol

from netops.application.errors import NotFoundError
from netops.application.identity import Principal, Role
from netops.application.ports import Clock
from netops.domain.errors import InvalidValueError

KEY_PREFIX = "nsp"
KEY_PATTERN = re.compile(
    rf"^{KEY_PREFIX}_(?P<key_id>[0-9a-f]{{12}})_(?P<secret>[A-Za-z0-9_-]{{43}})$"
)
OWNER_PATTERN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._@-]{0,254}$")


@dataclass(frozen=True, slots=True)
class ApiKeyRecord:
    key_id: str
    secret_hash: str
    owner: str
    roles: frozenset[Role]
    created_at: datetime
    revoked_at: datetime | None = None

    @property
    def is_active(self) -> bool:
        return self.revoked_at is None


@dataclass(frozen=True, slots=True)
class IssuedApiKey:
    record: ApiKeyRecord
    plaintext: str  # shown once, never stored


class ApiKeyStore(Protocol):
    def add(self, record: ApiKeyRecord) -> None: ...

    def find(self, key_id: str) -> ApiKeyRecord | None: ...

    def revoke(self, key_id: str, *, at: datetime) -> bool:
        """Mark the key as revoked; False if there is no such key."""
        ...

    def all(self) -> list[ApiKeyRecord]: ...


def _digest(secret: str) -> str:
    return hashlib.sha256(secret.encode()).hexdigest()


class ApiKeyService:
    """Implements the Authenticator port, plus the administration of keys."""

    def __init__(self, *, store: ApiKeyStore, clock: Clock) -> None:
        self._store = store
        self._clock = clock

    def issue(self, owner: str, roles: set[Role]) -> IssuedApiKey:
        if not OWNER_PATTERN.fullmatch(owner):
            raise InvalidValueError(f"invalid owner '{owner}'")
        if not roles:
            raise InvalidValueError("an API key needs at least one role")
        key_id = secrets.token_hex(6)
        secret = secrets.token_urlsafe(32)
        record = ApiKeyRecord(
            key_id=key_id,
            secret_hash=_digest(secret),
            owner=owner,
            roles=frozenset(roles),
            created_at=self._clock.now(),
        )
        self._store.add(record)
        return IssuedApiKey(record=record, plaintext=f"{KEY_PREFIX}_{key_id}_{secret}")

    def revoke(self, key_id: str) -> None:
        if not self._store.revoke(key_id, at=self._clock.now()):
            raise NotFoundError(f"API key {key_id} not found")

    def list_keys(self) -> list[ApiKeyRecord]:
        return sorted(self._store.all(), key=lambda r: r.created_at)

    def authenticate(self, api_key: str) -> Principal | None:
        match = KEY_PATTERN.fullmatch(api_key)
        if match is None:
            return None
        record = self._store.find(match["key_id"])
        if record is None or not record.is_active:
            return None
        # Constant-time comparison: the response time does not leak how much matched.
        if not hmac.compare_digest(record.secret_hash, _digest(match["secret"])):
            return None
        return Principal(name=record.owner, roles=record.roles)
