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
    """The network (cloud API, Terraform) refused or failed to carry out the change."""
