"""Authentication and authorization exceptions.

These exceptions integrate with Stackemic's error handling system
and can be caught by error mappers to produce appropriate HTTP responses.
"""

from typing import Any, Dict, List, Optional

from stackemic.core.errors import StackemicError


class AuthError(Exception):
    """Base class for authentication/authorization errors."""

    status_code: int = 401
    error_code: str = "auth_error"

    def __init__(
        self,
        message: str = "Authentication error",
        *,
        status_code: Optional[int] = None,
        error_code: Optional[str] = None,
        details: Optional[dict] = None,
    ):
        super().__init__(message)
        self.message = message
        if status_code is not None:
            self.status_code = status_code
        if error_code is not None:
            self.error_code = error_code
        self.details = details or {}

    def to_dict(self) -> dict:
        """Convert to dictionary for JSON response."""
        result: dict[str, Any] = {
            "error": self.error_code,
            "message": self.message,
        }
        if self.details:
            result["details"] = self.details
        return result


class AuthenticationRequired(AuthError):
    """Raised when authentication is required but not provided.

    HTTP Status: 401 Unauthorized
    """

    status_code = 401
    error_code = "authentication_required"

    def __init__(
        self,
        message: str = "Authentication required",
        **kwargs: Any,
    ) -> None:
        super().__init__(message, **kwargs)


class InvalidCredentials(AuthError):
    """Raised when provided credentials are invalid.

    HTTP Status: 401 Unauthorized
    """

    status_code = 401
    error_code = "invalid_credentials"

    def __init__(
        self,
        message: str = "Invalid credentials",
        **kwargs: Any,
    ) -> None:
        super().__init__(message, **kwargs)


class TokenExpired(AuthError):
    """Raised when a token has expired.

    HTTP Status: 401 Unauthorized
    """

    status_code = 401
    error_code = "token_expired"

    def __init__(
        self,
        message: str = "Token has expired",
        **kwargs: Any,
    ) -> None:
        super().__init__(message, **kwargs)


class InvalidToken(AuthError):
    """Raised when a token is malformed or invalid.

    HTTP Status: 401 Unauthorized
    """

    status_code = 401
    error_code = "invalid_token"

    def __init__(
        self,
        message: str = "Invalid token",
        **kwargs: Any,
    ) -> None:
        super().__init__(message, **kwargs)


class PermissionDenied(AuthError):
    """Raised when user lacks required permissions.

    HTTP Status: 403 Forbidden
    """

    status_code = 403
    error_code = "permission_denied"

    def __init__(
        self,
        message: str = "Permission denied",
        *,
        required_permissions: Optional[List[str]] = None,
        **kwargs: Any,
    ) -> None:
        if required_permissions:
            details = kwargs.setdefault("details", {})
            if isinstance(details, dict):
                cast_details: Dict[str, Any] = details
                cast_details["required_permissions"] = required_permissions
        super().__init__(message, **kwargs)


class AccountDisabled(AuthError):
    """Raised when user account is disabled.

    HTTP Status: 403 Forbidden
    """

    status_code = 403
    error_code = "account_disabled"

    def __init__(
        self,
        message: str = "Account is disabled",
        **kwargs: Any,
    ) -> None:
        super().__init__(message, **kwargs)


class APIKeyInvalid(AuthError):
    """Raised when API key is invalid or revoked.

    HTTP Status: 401 Unauthorized
    """

    status_code = 401
    error_code = "api_key_invalid"

    def __init__(
        self,
        message: str = "Invalid or revoked API key",
        **kwargs: Any,
    ) -> None:
        super().__init__(message, **kwargs)


class IdentityProviderUnavailable(StackemicError):
    """The signing keys of an external identity provider cannot be read (503)."""

    status = 503
    code = "identity_provider_unavailable"
    safe_to_expose = True

    def __init__(self, *, retry_after: int) -> None:
        super().__init__("The identity provider cannot be reached. Try again later.")
        self.headers = {"Retry-After": str(retry_after)}


__all__ = [
    "AuthError",
    "AuthenticationRequired",
    "InvalidCredentials",
    "TokenExpired",
    "InvalidToken",
    "PermissionDenied",
    "AccountDisabled",
    "APIKeyInvalid",
    "IdentityProviderUnavailable",
]
