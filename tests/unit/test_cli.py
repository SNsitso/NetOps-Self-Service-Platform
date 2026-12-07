"""The `netops api-key` administration command."""

import pytest

from netops.application.api_keys import ApiKeyService
from netops.cli import main
from tests.fakes import FixedClock, InMemoryApiKeyStore


@pytest.fixture
def service() -> ApiKeyService:
    return ApiKeyService(store=InMemoryApiKeyStore(), clock=FixedClock())


def run(service: ApiKeyService, *argv: str) -> int:
    return main(list(argv), service_factory=lambda: service)


def test_create_prints_the_key_once_on_stdout(
    service: ApiKeyService, capsys: pytest.CaptureFixture[str]
) -> None:
    code = run(service, "api-key", "create", "--owner", "alice", "--role", "requester")
    out, err = capsys.readouterr()

    assert code == 0
    key = out.strip()
    assert service.authenticate(key) is not None
    assert "cannot be shown again" in err
    assert key not in err  # stdout only, so it can be piped to a secret manager


def test_list_never_shows_secrets(
    service: ApiKeyService, capsys: pytest.CaptureFixture[str]
) -> None:
    run(service, "api-key", "create", "--owner", "bob", "--role", "approver", "--role", "requester")
    key = capsys.readouterr().out.strip()
    key_id, secret = key.split("_", 2)[1:]

    run(service, "api-key", "revoke", key_id)
    run(service, "api-key", "list")
    out = capsys.readouterr().out

    assert key_id in out
    assert "approver,requester" in out
    assert "revoked 2026-12-07" in out
    assert secret not in out


def test_errors_exit_with_status_1(
    service: ApiKeyService, capsys: pytest.CaptureFixture[str]
) -> None:
    assert run(service, "api-key", "revoke", "000000000000") == 1
    assert run(service, "api-key", "create", "--owner", "bad name", "--role", "approver") == 1
    assert "error:" in capsys.readouterr().err


def test_unknown_roles_are_refused_by_the_parser(service: ApiKeyService) -> None:
    with pytest.raises(SystemExit):
        run(service, "api-key", "create", "--owner", "alice", "--role", "admin")


def test_resume_starts_missing_workflows(capsys: pytest.CaptureFixture[str]) -> None:
    from netops.application.change_requests import ChangeRequestService
    from netops.domain.change_request.policy import ChangePolicy
    from tests.fakes import FakeOrchestrator, InMemoryUnitOfWork

    orchestrator = FakeOrchestrator()
    service = ChangeRequestService(
        uow=InMemoryUnitOfWork(),
        clock=FixedClock(),
        policy=ChangePolicy(),
        orchestrator=orchestrator,
    )
    assert main(["change-requests", "resume"], change_requests_factory=lambda: service) == 0
    assert "0 workflow(s)" in capsys.readouterr().err

    orchestrator.down = True
    from netops.application.errors import UnavailableError

    service.resume_pending = lambda: (_ for _ in ()).throw(UnavailableError("down"))  # type: ignore[method-assign]
    assert main(["change-requests", "resume"], change_requests_factory=lambda: service) == 1
