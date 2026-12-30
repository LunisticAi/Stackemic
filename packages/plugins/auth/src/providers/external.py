"""Verify the access tokens of external identity providers."""

from __future__ import annotations

import logging
import threading
import time
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from functools import partial
from typing import Any, cast
from urllib.parse import urlsplit

import jwt
from stackemic.databases.pool import run_off_serving_loop
from stackemic.transport.request import VerifiedIdentity

from ..exceptions import IdentityProviderUnavailable

logger = logging.getLogger("stackemic.auth")

_ALGORITHMS = frozenset(
    {"RS256", "RS384", "RS512", "PS256", "PS384", "PS512", "ES256", "ES384", "ES512", "EdDSA"}
)
_KEY_LIFETIME = 3600.0
# An unknown key id asks the provider again, at most once in this time.
_REFRESH_COOLDOWN = 30.0
_RETRY_AFTER_FAILURE = 5
_FETCH_TIMEOUT = 5.0
_CLOCK_SKEW = 30


@dataclass(frozen=True)
class ExternalIssuer:
    """An identity provider whose access tokens the routes of the application accept.

    Attributes:
        issuer: The exact ``iss`` value of its tokens, with a final slash if they have one.
        audience: The ``aud`` value, or values, of the tokens made for this application.
        jwks_uri: The address of its public signing keys.
        algorithm: The signing algorithm. A shared secret is not accepted.
    """

    issuer: str
    audience: str | Sequence[str]
    jwks_uri: str
    algorithm: str = "RS256"

    def __post_init__(self) -> None:
        if self.algorithm not in _ALGORITHMS:
            raise ValueError(
                f"ExternalIssuer algorithm {self.algorithm!r} is not one with a public key: "
                f"{', '.join(sorted(_ALGORITHMS))}."
            )
        if not isinstance(self.issuer, str) or not self.issuer.strip():
            raise ValueError("ExternalIssuer issuer must be the 'iss' value of the tokens.")
        audiences = (self.audience,) if isinstance(self.audience, str) else tuple(self.audience)
        if not audiences or not all(isinstance(item, str) and item.strip() for item in audiences):
            raise ValueError(
                "ExternalIssuer audience must name this application. Without it, a token made "
                "for another service would be accepted."
            )
        object.__setattr__(self, "audience", audiences)
        parts = urlsplit(str(self.jwks_uri))
        loopback = parts.hostname in {"localhost", "127.0.0.1", "::1"}
        if not parts.hostname or not (
            parts.scheme == "https" or (parts.scheme == "http" and loopback)
        ):
            raise ValueError(f"ExternalIssuer jwks_uri {self.jwks_uri!r} must be an https URL.")


class _SigningKeys:
    """The public keys of one issuer, by key id."""

    def __init__(self, issuer: ExternalIssuer) -> None:
        self._issuer = issuer.issuer
        self._client = jwt.PyJWKClient(issuer.jwks_uri, cache_jwk_set=False, timeout=_FETCH_TIMEOUT)
        self._lock = threading.Lock()
        self._keys: dict[str, jwt.PyJWK] = {}
        self._fresh_until = 0.0
        self._next_fetch = 0.0
        self._failed = False

    def cached(self, key_id: str) -> jwt.PyJWK | None:
        return self._keys.get(key_id) if time.monotonic() < self._fresh_until else None

    def load(self, key_id: str) -> jwt.PyJWK | None:
        """The key, after a fetch when it is not known and the last fetch is not recent."""

        with self._lock:
            key = self.cached(key_id)
            if key is not None:
                return key
            if time.monotonic() >= self._next_fetch:
                self._fetch()
            if self._failed:
                raise IdentityProviderUnavailable(retry_after=_RETRY_AFTER_FAILURE)
            return self.cached(key_id)

    def _fetch(self) -> None:
        try:
            keys = {str(key.key_id): key for key in self._client.get_signing_keys()}
        except (jwt.PyJWTError, ValueError) as error:
            logger.warning("Cannot read the signing keys of issuer %s: %s", self._issuer, error)
            self._failed = True
            self._next_fetch = time.monotonic() + _RETRY_AFTER_FAILURE
            return
        now = time.monotonic()
        self._keys = keys
        self._failed = False
        self._fresh_until = now + _KEY_LIFETIME
        self._next_fetch = now + _REFRESH_COOLDOWN


class ExternalTokenVerifier:
    """Verify the tokens of one external issuer."""

    def __init__(self, issuer: ExternalIssuer) -> None:
        self._config = issuer
        self._keys = _SigningKeys(issuer)

    async def verify(self, token: str) -> dict[str, Any] | None:
        """The claims of a token that is valid for this application, or ``None``.

        Raises ``IdentityProviderUnavailable`` when the keys cannot be read, because the
        token is then neither accepted nor refused.
        """

        config = self._config
        try:
            header = jwt.get_unverified_header(token)
        except jwt.PyJWTError:
            return None
        key_id = header.get("kid")
        if header.get("alg") != config.algorithm or not isinstance(key_id, str):
            return None
        key = self._keys.cached(key_id)
        if key is None:
            key = await run_off_serving_loop(partial(self._keys.load, key_id))
        if key is None:
            return None
        try:
            claims = jwt.decode(
                token,
                key,
                algorithms=[config.algorithm],
                issuer=config.issuer,
                audience=list(config.audience),
                leeway=_CLOCK_SKEW,
                options={"require": ["exp", "iss", "aud", "sub"]},
            )
        except jwt.PyJWTError:
            return None
        return cast("dict[str, Any]", claims)


class ExternalIssuers:
    """The external issuers of one application."""

    def __init__(self, issuers: Sequence[ExternalIssuer]) -> None:
        self._verifiers = {issuer.issuer: ExternalTokenVerifier(issuer) for issuer in issuers}

    async def identity(self, token: str) -> VerifiedIdentity | None:
        """Who the token names, when one of the issuers signed it for this application."""

        if not self._verifiers or not token:
            return None
        try:
            # Only selects the verifier. The verifier checks the signature and each claim.
            issuer = jwt.decode(token, options={"verify_signature": False}).get("iss")
        except jwt.PyJWTError:
            return None
        verifier = self._verifiers.get(issuer) if isinstance(issuer, str) else None
        claims = await verifier.verify(token) if verifier is not None else None
        if not claims:
            return None
        client_id = claims.get("azp") or claims.get("client_id")
        return VerifiedIdentity(
            issuer=issuer,
            subject=claims["sub"],
            client_id=str(client_id) if client_id else None,
            scopes=_scopes(claims),
            claims=claims,
        )


def _scopes(claims: Mapping[str, Any]) -> tuple[str, ...]:
    raw = claims.get("scope", claims.get("scp"))
    if isinstance(raw, str):
        return tuple(raw.split())
    if isinstance(raw, (list, tuple)):
        return tuple(str(item) for item in raw)
    return ()


__all__ = ["ExternalIssuer", "ExternalIssuers", "ExternalTokenVerifier"]
