"""Errors that tools turn into ``{"error": code, "message": ..., "action": ...}``."""

from __future__ import annotations


class PublisherError(Exception):
    code = "error"

    def __init__(self, message: str, *, provider: str | None = None, action: str | None = None,
                 status: int | None = None, retry_after: float | None = None):
        super().__init__(message)
        self.message = message
        self.provider = provider
        self.action = action
        self.status = status
        self.retry_after = retry_after

    def as_dict(self) -> dict:
        d = {"error": self.code, "message": self.message, "provider": self.provider, "action": self.action,
             "http_status": self.status, "retry_after_s": self.retry_after}
        return {k: v for k, v in d.items() if v is not None}


class ConfigError(PublisherError):
    code = "configuration_error"


class InvalidIdentifier(PublisherError):
    code = "invalid_identifier"


class NotFound(PublisherError):
    code = "not_found"


class MissingCredentials(PublisherError):
    code = "missing_credentials"


class AuthFailed(PublisherError):
    """The provider rejected the credentials, or they lack the privilege for this endpoint."""
    code = "auth_failed"


class AccessRestricted(PublisherError):
    """The record exists, but its full text is not available to this caller."""
    code = "access_restricted"


class PublishedVersionUnavailable(AccessRestricted):
    """Only a preprint of a published article could be retrieved, and the caller did not ask for one."""
    code = "published_version_unavailable"


class RateLimited(PublisherError):
    code = "rate_limited"


class Unavailable(PublisherError):
    """Network failure, timeout, 5xx after retries, or open circuit breaker."""
    code = "provider_unavailable"


class Unsupported(PublisherError):
    code = "unsupported"


class BadResponse(PublisherError):
    code = "bad_response"
