"""API key authentication provider."""

from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Awaitable, Callable, Optional

from ..utils import api_key_locator, generate_api_key

KeyLoader = Callable[[str], Awaitable[Optional[Any]]]


@dataclass
class APIKeyProvider:
    """API key authentication provider.

    Authenticates requests using API keys from headers.

    `key_loader` receives the indexed public locator and returns at most one
    API key object. The returned object must implement
    `verify_key(raw_key: str) -> bool`; otherwise authentication fails closed.
    It must also expose the key owner as a `user` attribute, which
    `authenticate` returns. `BaseAPIKey` stores only `user_id`, so a concrete
    key model declares the `user` relationship itself. A verified key without
    a `user` attribute raises `TypeError`.

    Attributes:
        key_loader: Async function to load one API key by locator.
        header_name: HTTP header name for API key (default: X-API-Key).
        scheme_name: Name for OpenAPI documentation.
    """

    key_loader: KeyLoader
    header_name: str = "X-API-Key"
    scheme_name: str = "apiKey"

    async def authenticate(self, request: Any) -> Optional[Any]:
        """Authenticate a request using API key."""
        key = request.headers.get(self.header_name)
        if not key:
            return None

        try:
            locator = api_key_locator(key)
        except ValueError:
            return None

        api_key = await self.key_loader(locator)
        if api_key is None:
            return None

        verifier = getattr(api_key, "verify_key", None)
        if not callable(verifier) or not bool(verifier(key)):
            return None

        if hasattr(api_key, "is_active") and not api_key.is_active:
            return None

        if hasattr(api_key, "expires_at") and api_key.expires_at is not None:
            now = datetime.now(timezone.utc)
            expires = api_key.expires_at
            if expires.tzinfo is None:
                expires = expires.replace(tzinfo=timezone.utc)
            if now > expires:
                return None

        if hasattr(api_key, "is_valid") and callable(api_key.is_valid):
            if not api_key.is_valid():
                return None

        if not hasattr(api_key, "user"):
            raise TypeError(
                f"{type(api_key).__name__} must expose a `user` attribute so that "
                "APIKeyProvider can return the key owner."
            )

        if hasattr(api_key, "last_used_at"):
            try:
                api_key.last_used_at = datetime.now(timezone.utc)
            except Exception:
                pass

        user = api_key.user
        if user is None or not bool(getattr(user, "is_active", True)):
            return None
        return user

    def extract_key(self, request: Any) -> Optional[str]:
        """Extract API key from request without validation.

        Useful for logging or rate limiting by key.

        Args:
            request: The HTTP request object.

        Returns:
            The API key string if present, None otherwise.
        """
        key = request.headers.get(self.header_name)
        return key if isinstance(key, str) else None

    def get_openapi_security_scheme(self) -> dict:
        """Get OpenAPI security scheme definition.

        Returns:
            OpenAPI 3.0 security scheme for documentation.
        """
        return {
            "type": "apiKey",
            "in": "header",
            "name": self.header_name,
            "description": f"API key authentication. Pass key in '{self.header_name}' header.",
        }


__all__ = ["APIKeyProvider", "generate_api_key"]
