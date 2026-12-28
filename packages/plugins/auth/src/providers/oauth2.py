"""OAuth2 password flow provider.

Implements the OAuth2 Resource Owner Password Credentials flow,
commonly used for first-party applications where the user trusts
the application with their credentials.

Example:
    from stackemic.plugins.auth import OAuth2PasswordFlow, JWTProvider

    oauth2 = OAuth2PasswordFlow(user_loader=load_user_by_email, token_url="/auth/token")

    # In your token endpoint:
    @POST("/auth/token")
    async def login(request):
        return await oauth2.authenticate(request, jwt_provider=jwt_provider)
"""

from dataclasses import dataclass
from typing import Any, Awaitable, Callable, Dict, Optional

import anyio

from ..utils import token_version_of, verify_password

# Type alias for user loader function
UserLoader = Callable[[str], Awaitable[Optional[Any]]]

_DUMMY_PASSWORD_HASH = "$2b$12$1pjIZ3CgsMUpOUYYNXT8.uDZ..H2v6sX7SETDzmggMUleDIE0ovyW"
_PASSWORD_VERIFY_LIMITER = anyio.CapacityLimiter(8)


def _verify_dummy_password(password: str) -> bool:
    return verify_password(password, _DUMMY_PASSWORD_HASH)


@dataclass
class OAuth2PasswordFlow:
    """OAuth2 password credentials flow handler.

    This implements the token endpoint for OAuth2 password flow,
    allowing users to exchange username/password for access tokens.

    Attributes:
        user_loader: Async function that loads a user by username/email (login) or
            by subject (refresh). Required.
        token_url: The URL where token requests are sent.
        scopes: Optional dict of available scopes.
    """

    user_loader: UserLoader
    token_url: str = "/auth/token"
    scopes: Optional[Dict[str, str]] = None

    async def authenticate(
        self,
        request: Any,
        jwt_provider: Any,
        *,
        include_refresh_token: bool = True,
    ) -> Dict[str, Any]:
        """Authenticate user and generate tokens.

        Processes an OAuth2 token request from form data.

        Args:
            request: The HTTP request object (Starlette Request).
            jwt_provider: JWTProvider instance for token generation.
            include_refresh_token: Whether to include refresh token.

        Returns:
            Dict with access_token, token_type, and optionally refresh_token.

        Raises:
            Raises exceptions that should be caught and converted to HTTP responses.

        Example:
            result = await oauth2.authenticate(request, load_user, jwt)
            return JSONResponse(result)
        """
        from ..exceptions import AccountDisabled, InvalidCredentials

        # Parse form data
        try:
            form = await request.form()
        except Exception:
            raise InvalidCredentials("Invalid request format")

        username = form.get("username")
        password = form.get("password")
        grant_type = form.get("grant_type", "password")
        scope = form.get("scope", "")

        # Validate grant type
        if grant_type != "password":
            raise InvalidCredentials(f"Unsupported grant_type: {grant_type}. Use 'password'.")

        # Validate required fields
        if not username or not password:
            raise InvalidCredentials("Username and password are required")

        # Load user
        user = await self.user_loader(username)
        if user is None:
            await anyio.to_thread.run_sync(
                _verify_dummy_password,
                password,
                limiter=_PASSWORD_VERIFY_LIMITER,
            )
            raise InvalidCredentials("Invalid username or password")

        # Verify password
        password_valid = await anyio.to_thread.run_sync(
            user.verify_password,
            password,
            limiter=_PASSWORD_VERIFY_LIMITER,
        )
        if not password_valid:
            raise InvalidCredentials("Invalid username or password")

        # Check if account is active
        if hasattr(user, "is_active") and not user.is_active:
            raise AccountDisabled("Account is disabled")

        # Generate tokens
        token_data = {"sub": str(user.id)}

        # Add scopes if requested and valid
        if scope and self.scopes:
            requested_scopes = scope.split()
            valid_scopes = [s for s in requested_scopes if s in self.scopes]
            if valid_scopes:
                token_data["scope"] = " ".join(valid_scopes)

        access_token = jwt_provider.create_access_token(
            token_data, token_version=token_version_of(user)
        )

        result = {
            "access_token": access_token,
            "token_type": "bearer",
        }

        if include_refresh_token:
            refresh_token = jwt_provider.create_refresh_token(
                {"sub": str(user.id)}, token_version=token_version_of(user)
            )
            result["refresh_token"] = refresh_token

        # Add expiration info
        result["expires_in"] = jwt_provider.config.access_token_expire_minutes * 60

        if scope and self.scopes:
            result["scope"] = " ".join(valid_scopes) if valid_scopes else ""

        return result

    async def refresh(
        self,
        request: Any,
        jwt_provider: Any,
    ) -> Dict[str, Any]:
        """Refresh an access token using a refresh token.

        The refresh token is accepted only while its ``tv`` claim equals the
        user's current ``token_version`` and the user is active.

        Args:
            request: The HTTP request object.
            jwt_provider: JWTProvider instance.

        Returns:
            Dict with new access_token.

        Example:
            result = await oauth2.refresh(request, jwt)
            return JSONResponse(result)
        """
        from ..exceptions import InvalidToken

        try:
            form = await request.form()
        except Exception:
            raise InvalidToken("Invalid request format")

        refresh_token = form.get("refresh_token")
        grant_type = form.get("grant_type", "refresh_token")

        if grant_type != "refresh_token":
            raise InvalidToken("Invalid grant_type for refresh")

        if not refresh_token:
            raise InvalidToken("Refresh token is required")

        # Verify refresh token
        payload = jwt_provider.verify_token(refresh_token, token_type="refresh")
        if payload is None:
            raise InvalidToken("Invalid or expired refresh token")

        user_id = payload.get("sub")
        if not user_id:
            raise InvalidToken("Invalid refresh token payload")

        if self.user_loader is None:
            raise InvalidToken("User loader is not configured")
        user = await self.user_loader(user_id)
        if user is None:
            raise InvalidToken("User not found")
        if hasattr(user, "is_active") and not user.is_active:
            raise InvalidToken("Account is disabled")
        if payload.get("tv") != token_version_of(user):
            raise InvalidToken("Refresh token was revoked")

        # Generate new access token
        access_token = jwt_provider.create_access_token(
            {"sub": user_id}, token_version=token_version_of(user)
        )

        return {
            "access_token": access_token,
            "token_type": "bearer",
            "expires_in": jwt_provider.config.access_token_expire_minutes * 60,
        }

    def get_openapi_security_scheme(self) -> Dict[str, Any]:
        """Get OpenAPI security scheme definition.

        Returns:
            OpenAPI 3.0 security scheme for documentation.
        """
        scheme = {
            "type": "oauth2",
            "flows": {
                "password": {
                    "tokenUrl": self.token_url,
                    "scopes": self.scopes or {},
                }
            },
        }
        return scheme


__all__ = ["OAuth2PasswordFlow"]
