"""Stackemic auth plugin module."""

from stackemic.transport.request import VerifiedIdentity

from .config import AuthConfig
from .context import (
    CurrentUserProxy,
    current_user,
    get_current_user,
    reset_current_user,
    set_current_user,
)
from .exceptions import (
    AccountDisabled,
    APIKeyInvalid,
    AuthenticationRequired,
    AuthError,
    IdentityProviderUnavailable,
    InvalidCredentials,
    InvalidToken,
    PermissionDenied,
    TokenExpired,
)
from .models import BaseAPIKey, BaseUser, BaseUserRole, assign_user_roles
from .plugin import Auth
from .providers import (
    APIKeyProvider,
    ExternalIssuer,
    JWTConfig,
    JWTProvider,
    OAuth2PasswordFlow,
)
from .runtime import SessionAuthResolver
from .utils import (
    constant_time_compare,
    generate_api_key,
    generate_secret_key,
    hash_password,
    needs_rehash,
    verify_password,
)

__all__ = [
    "current_user",
    "get_current_user",
    "set_current_user",
    "reset_current_user",
    "CurrentUserProxy",
    "AuthConfig",
    "BaseUser",
    "BaseUserRole",
    "BaseAPIKey",
    "assign_user_roles",
    "hash_password",
    "verify_password",
    "needs_rehash",
    "generate_secret_key",
    "generate_api_key",
    "constant_time_compare",
    "AuthError",
    "AuthenticationRequired",
    "InvalidCredentials",
    "TokenExpired",
    "InvalidToken",
    "PermissionDenied",
    "AccountDisabled",
    "APIKeyInvalid",
    "IdentityProviderUnavailable",
    "ExternalIssuer",
    "JWTProvider",
    "JWTConfig",
    "OAuth2PasswordFlow",
    "APIKeyProvider",
    "SessionAuthResolver",
    "VerifiedIdentity",
    "Auth",
]
