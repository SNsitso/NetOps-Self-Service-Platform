"""PostgreSQL storage of API keys."""

from netops.application.api_keys import ApiKeyService
from netops.application.identity import Role
from netops.bootstrap import Database, build_api_key_service
from netops.infrastructure.db.api_key_store import SqlApiKeyStore
from tests.fakes import T0


def test_issue_authenticate_and_revoke(db: Database) -> None:
    service: ApiKeyService = build_api_key_service(db)
    issued = service.issue("bob", {Role.APPROVER, Role.REQUESTER})

    principal = service.authenticate(issued.plaintext)
    assert principal is not None
    assert (principal.name, principal.roles) == ("bob", frozenset({Role.APPROVER, Role.REQUESTER}))

    service.revoke(issued.record.key_id)
    service.revoke(issued.record.key_id)  # idempotent
    assert service.authenticate(issued.plaintext) is None

    [listed] = service.list_keys()
    assert listed.key_id == issued.record.key_id
    assert listed.revoked_at is not None


def test_revoking_an_unknown_key(db: Database) -> None:
    assert SqlApiKeyStore(db.sessions).revoke("000000000000", at=T0) is False
