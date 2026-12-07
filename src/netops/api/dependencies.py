"""FastAPI dependencies: the bridge between HTTP and the application layer."""

from __future__ import annotations

from typing import Annotated

from fastapi import Depends, Request, Security
from fastapi.security import APIKeyHeader

from netops.api.problems import AuthenticationError
from netops.application.change_requests import ChangeRequestService
from netops.application.identity import Principal
from netops.application.ports import Authenticator

# auto_error=False: we raise our own error, so the 401 is a Problem Details response.
api_key_header = APIKeyHeader(name="X-API-Key", auto_error=False)


def get_service(request: Request) -> ChangeRequestService:
    service: ChangeRequestService = request.app.state.service
    return service


def get_principal(
    request: Request, api_key: Annotated[str | None, Security(api_key_header)]
) -> Principal:
    authenticator: Authenticator = request.app.state.authenticator
    principal = authenticator.authenticate(api_key) if api_key else None
    if principal is None:
        raise AuthenticationError
    return principal


Service = Annotated[ChangeRequestService, Depends(get_service)]
CurrentPrincipal = Annotated[Principal, Depends(get_principal)]
