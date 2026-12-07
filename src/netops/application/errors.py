"""Errors raised by use cases; the API turns each of them into one HTTP status."""


class ApplicationError(Exception):
    """Base class for use case errors."""


class NotFoundError(ApplicationError):
    """The requested change request does not exist."""


class PermissionDeniedError(ApplicationError):
    """The caller is authenticated but not allowed to do this."""


class ConflictError(ApplicationError):
    """The change conflicts with another one written at the same time."""


class ProvisioningError(ApplicationError):
    """The network (cloud API, Terraform) refused or failed to carry out the change.

    `transient` errors (throttling, timeouts) are worth retrying; others (invalid
    configuration, permission denied) will fail again the same way.
    """

    def __init__(self, message: str, *, transient: bool = False) -> None:
        super().__init__(message)
        self.transient = transient


class UnavailableError(ApplicationError):
    """A dependency needed for this request (e.g. the workflow engine) cannot be reached."""
