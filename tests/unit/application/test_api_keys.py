"""Personal API keys: issue, authenticate, revoke."""

import pytest

from netops.application.api_keys import KEY_PATTERN, ApiKeyService
from netops.application.errors import NotFoundError
from netops.application.identity import Role
from netops.domain.errors import InvalidValueError
from tests.fakes import FixedClock, InMemoryApiKeyStore


@pytest.fixture
def store() -> InMemoryApiKeyStore:
    return InMemoryApiKeyStore()


@pytest.fixture
def clock() -> FixedClock:
    return FixedClock()


@pytest.fixture
def service(store: InMemoryApiKeyStore, clock: FixedClock) -> ApiKeyService:
    return ApiKeyService(store=store, clock=clock)


def test_an_issued_key_authenticates_its_owner_with_their_roles(service: ApiKeyService) -> None:
    issued = service.issue("alice", {Role.REQUESTER, Role.APPROVER})

    principal = service.authenticate(issued.plaintext)

    assert principal is not None
    assert principal.name == "alice"
    assert principal.roles == {Role.REQUESTER, Role.APPROVER}
    assert KEY_PATTERN.fullmatch(issued.plaintext)


def test_the_secret_is_never_stored(service: ApiKeyService, store: InMemoryApiKeyStore) -> None:
    issued = service.issue("alice", {Role.REQUESTER})
    secret = issued.plaintext.split("_", 2)[2]

    stored = store.records[issued.record.key_id]
    assert secret not in repr(stored)
    assert len(stored.secret_hash) == 64  # SHA-256 hex digest


def test_every_key_is_unique(service: ApiKeyService) -> None:
    keys = {service.issue("alice", {Role.REQUESTER}).plaintext for _ in range(50)}
    assert len(keys) == 50


@pytest.mark.parametrize(
    "tamper",
    [
        lambda k: k[:-1] + ("A" if k[-1] != "A" else "B"),  # wrong secret
        lambda k: k.replace("nsp_", "xyz_"),  # wrong prefix
        lambda k: k[:4] + "000000000000" + k[16:],  # unknown key id
        lambda k: k + "x",  # wrong length
        lambda k: "",
    ],
)
def test_tampered_keys_are_refused(service: ApiKeyService, tamper: object) -> None:
    issued = service.issue("alice", {Role.REQUESTER})
    assert callable(tamper)
    assert service.authenticate(tamper(issued.plaintext)) is None


def test_a_revoked_key_stops_working_at_once(service: ApiKeyService, clock: FixedClock) -> None:
    issued = service.issue("alice", {Role.REQUESTER})

    service.revoke(issued.record.key_id)
    service.revoke(issued.record.key_id)  # idempotent

    assert service.authenticate(issued.plaintext) is None
    assert service.list_keys()[0].revoked_at == clock.now()


def test_revoking_an_unknown_key(service: ApiKeyService) -> None:
    with pytest.raises(NotFoundError):
        service.revoke("000000000000")


@pytest.mark.parametrize("owner", ["", " alice", "alice smith", "-alice", "a" * 256])
def test_owner_names_are_validated(service: ApiKeyService, owner: str) -> None:
    with pytest.raises(InvalidValueError, match="owner"):
        service.issue(owner, {Role.REQUESTER})


def test_a_key_needs_a_role(service: ApiKeyService) -> None:
    with pytest.raises(InvalidValueError, match="role"):
        service.issue("alice", set())


def test_keys_are_listed_oldest_first(service: ApiKeyService, clock: FixedClock) -> None:
    service.issue("bob", {Role.APPROVER})
    clock.advance(minutes=1)
    service.issue("alice", {Role.REQUESTER})

    assert [k.owner for k in service.list_keys()] == ["bob", "alice"]
