"""JWT (JSON Web Token) authentication provider.

Provides secure token generation and validation for stateless authentication.
Supports access tokens (short-lived) and refresh tokens (long-lived).

Example:
    from stackemic.plugins.auth import JWTProvider, JWTConfig

    jwt = JWTProvider(JWTConfig(
        secret_key="your-secret-key",
        algorithm="HS256",
        access_token_expire_minutes=30,
    ))

    # Create tokens
    access_token = jwt.create_access_token({"sub": str(user.id)}, token_version=user.token_version)
    refresh_token = jwt.create_refresh_token(
        {"sub": str(user.id)}, token_version=user.token_version
    )

    # Verify token
    payload = jwt.verify_token(access_token)
    if payload:
        user_id = payload["sub"]
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Mapping, Optional, cast

import jwt

# RFC 7518 section 3.2: an HMAC key must be at least as long as the hash output.
_MIN_SECRET_KEY_BYTES = {"HS256": 32, "HS384": 48, "HS512": 64}


@dataclass
class JWTConfig:
    """Configuration for JWT authentication.

    Attributes:
        secret_key: Shared secret for signing and verifying tokens. Use a strong,
            random value of at least 32 bytes for HS256, 48 for HS384, and 64
            for HS512.
        algorithm: HMAC signing algorithm: HS256 (default), HS384, or HS512.
        access_token_expire_minutes: Access token lifetime (default: 30 minutes).
        refresh_token_expire_days: Refresh token lifetime (default: 7 days).
        issuer: Optional token issuer claim.
        audience: Optional token audience claim(s).
    """

    secret_key: str
    algorithm: str = "HS256"
    access_token_expire_minutes: int = 30
    refresh_token_expire_days: int = 7
    issuer: Optional[str] = None
    audience: Optional[List[str]] = None

    @classmethod
    def from_mapping(cls, raw: Mapping[str, Any]) -> "JWTConfig":
        if not isinstance(raw, Mapping):
            raise TypeError("`auth.jwt` must be a mapping.")
        return cls(**dict(raw))

    def __post_init__(self) -> None:
        if not self.secret_key:
            raise ValueError("secret_key is required for JWT configuration")
        minimum = (
            _MIN_SECRET_KEY_BYTES.get(self.algorithm) if isinstance(self.algorithm, str) else None
        )
        if minimum is None:
            allowed = ", ".join(_MIN_SECRET_KEY_BYTES)
            raise ValueError(f"algorithm must be one of {allowed}; got {self.algorithm!r}")
        key: Any = self.secret_key
        key_bytes = key.encode("utf-8") if isinstance(key, str) else bytes(key)
        if len(key_bytes) < minimum:
            raise ValueError(f"secret_key must be at least {minimum} bytes for {self.algorithm}")


class JWTProvider:
    """JWT token generation and validation provider.

    Handles creating and verifying JWT tokens for authentication.
    Supports both access tokens (short-lived) and refresh tokens (long-lived).
    """

    def __init__(self, config: JWTConfig):
        """Initialize JWT provider with configuration.

        Args:
            config: JWTConfig with secret key and options.
        """
        self.config = config

    def create_token(self, user_id: str, *, token_version: int, **claims: Any) -> str:
        """Create a signed JWT access token for a subject.

        This is a convenience wrapper used by higher-level auth APIs.
        It maps to an access token with a required ``sub`` claim plus any extra claims.
        """
        payload: Dict[str, Any] = {"sub": str(user_id)}
        payload.update(claims)
        return self.create_access_token(payload, token_version=token_version)

    def create_access_token(
        self,
        data: Dict[str, Any],
        expires_delta: Optional[timedelta] = None,
        *,
        token_version: int,
    ) -> str:
        """Create a short-lived access token.

        Args:
            data: Claims to include in the token (e.g., {"sub": "user_id"}).
            expires_delta: Optional custom expiration time.
            token_version: The user's current ``token_version``. Stored as the ``tv``
                claim; a password change bumps the stored value and revokes the token.

        Returns:
            Encoded JWT string.

        Example:
            token = jwt_provider.create_access_token(
                {"sub": str(user.id)}, token_version=user.token_version
            )
        """
        to_encode = data.copy()

        # Calculate expiration
        if expires_delta is None:
            expires_delta = timedelta(minutes=self.config.access_token_expire_minutes)
        expire = datetime.now(timezone.utc) + expires_delta

        # Add standard claims
        to_encode.update(
            {
                "exp": expire,
                "iat": datetime.now(timezone.utc),
                "type": "access",
                "tv": int(token_version),
            }
        )

        if self.config.issuer:
            to_encode["iss"] = self.config.issuer
        if self.config.audience:
            to_encode["aud"] = self.config.audience

        return cast(
            str,
            jwt.encode(
                to_encode,
                self.config.secret_key,
                algorithm=self.config.algorithm,
            ),
        )

    def create_refresh_token(
        self,
        data: Dict[str, Any],
        expires_delta: Optional[timedelta] = None,
        *,
        token_version: int,
    ) -> str:
        """Create a long-lived refresh token.

        Refresh tokens are used to obtain new access tokens without
        requiring the user to re-authenticate.

        Args:
            data: Claims to include (typically just user ID).
            expires_delta: Optional custom expiration time.
            token_version: The user's current ``token_version``, stored as the ``tv`` claim.

        Returns:
            Encoded JWT string.

        Example:
            refresh = jwt_provider.create_refresh_token(
                {"sub": str(user.id)}, token_version=user.token_version
            )
        """
        to_encode = data.copy()

        # Calculate expiration
        if expires_delta is None:
            expires_delta = timedelta(days=self.config.refresh_token_expire_days)
        expire = datetime.now(timezone.utc) + expires_delta

        # Add standard claims
        to_encode.update(
            {
                "exp": expire,
                "iat": datetime.now(timezone.utc),
                "type": "refresh",
                "tv": int(token_version),
            }
        )

        if self.config.issuer:
            to_encode["iss"] = self.config.issuer
        if self.config.audience:
            to_encode["aud"] = self.config.audience

        return cast(
            str,
            jwt.encode(
                to_encode,
                self.config.secret_key,
                algorithm=self.config.algorithm,
            ),
        )

    def decode_token(self, token: str) -> Dict[str, Any]:
        """Read the claims of a token that this provider signed.

        The signature is verified. Expiry, audience, issuer, and token type are
        not checked, so the result is not proof of identity. Use verify_token()
        for authentication.

        Args:
            token: Encoded JWT string.

        Returns:
            Decoded payload dictionary.

        Raises:
            jwt.InvalidTokenError: If the token is malformed or its signature
                does not match.
        """
        return cast(
            Dict[str, Any],
            jwt.decode(
                token,
                self.config.secret_key,
                algorithms=[self.config.algorithm],
                options={"verify_exp": False, "verify_aud": False},
            ),
        )

    def verify_token(
        self,
        token: str,
        token_type: str = "access",
    ) -> Optional[Dict[str, Any]]:
        """Verify a JWT token and return its payload.

        Validates the signature, expiration, and token type.

        Args:
            token: Encoded JWT string.
            token_type: Expected token type ("access" or "refresh").

        Returns:
            Decoded payload if valid, None otherwise.

        Example:
            payload = jwt_provider.verify_token(token)
            if payload:
                user_id = payload["sub"]
        """
        try:
            required_claims = ["exp", "iat", "type"]
            decode_options: Dict[str, Any] = {
                "options": {"require": required_claims},
            }
            if self.config.issuer:
                required_claims.append("iss")
                decode_options["issuer"] = self.config.issuer
            if self.config.audience:
                required_claims.append("aud")
                decode_options["audience"] = self.config.audience

            payload = jwt.decode(
                token,
                self.config.secret_key,
                algorithms=[self.config.algorithm],
                **decode_options,
            )

            # Verify token type
            if payload.get("type") != token_type:
                return None

            # Verify issuer if configured
            if self.config.issuer and payload.get("iss") != self.config.issuer:
                return None

            return cast(Dict[str, Any], payload)

        except jwt.ExpiredSignatureError:
            return None
        except jwt.InvalidTokenError:
            return None

    def get_token_expiry(self, token: str) -> Optional[datetime]:
        """Get the expiration time of a token.

        Args:
            token: Encoded JWT string.

        Returns:
            Expiration datetime, or None when the token has no expiry, is
            malformed, or was not signed by this provider.
        """
        try:
            payload = self.decode_token(token)
            exp = payload.get("exp")
            if exp:
                return datetime.fromtimestamp(exp, tz=timezone.utc)
            return None
        except Exception:
            return None


__all__ = ["JWTProvider", "JWTConfig"]
