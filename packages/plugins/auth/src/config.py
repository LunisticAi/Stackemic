"""Auth runtime configuration for Stackemic constructor wiring."""

from __future__ import annotations

from typing import Any, Callable, Iterable, Mapping, Optional, Sequence, Type

from stackemic.plugins.sdk import ConfiguredRecord

from .models import BaseAPIKey
from .providers.external import ExternalIssuer
from .providers.jwt import JWTConfig


def _normalized_model_key(value: str) -> str:
    return value.strip().lower()


def _resolve_user_model(value: Any, *, available_models: Iterable[Type[Any]]) -> Type[Any]:
    models = tuple(model for model in available_models if isinstance(model, type))
    if isinstance(value, type):
        return value

    if value is None:
        if len(models) == 1:
            return models[0]
        if len(models) == 0:
            raise TypeError(
                "`auth.user_model` is required when no persisted models are registered."
            )
        raise TypeError(
            "`auth.user_model` is required when more than one persisted model is registered."
        )

    if not isinstance(value, str) or not value.strip():
        raise TypeError("`auth.user_model` must be a model class or non-empty model name.")

    wanted = _normalized_model_key(value)
    matches = [
        model
        for model in models
        if wanted
        in {
            _normalized_model_key(model.__name__),
            _normalized_model_key(str(getattr(model, "__tablename__", ""))),
            _normalized_model_key(str(getattr(model, "__route__", ""))),
        }
    ]
    if len(matches) == 1:
        return matches[0]
    if len(matches) > 1:
        raise ValueError(f"`auth.user_model`={value!r} matched more than one registered model.")
    raise ValueError(
        f"`auth.user_model`={value!r} did not match any registered model name, route, or table."
    )


class AuthConfig(ConfiguredRecord):
    """Normalized constructor-level auth wiring for `Stackemic(...)`.

    Attributes:
        jwt: JWT configuration used to verify bearer tokens.
        user_model: SQLAlchemy/Stackemic user model class.
        subject_claim: JWT claim used to identify the user id.
        token_type: Expected token type (`access` by default).
        active_field: Optional boolean field checked on resolved users.
        tenant_claim: Optional verified JWT claim used for tenant isolation.
        external_user: Function from the ``VerifiedIdentity`` of an external token to an
            instance of the user model, or ``None``. Sync or async.
        external_issuers: Identity providers whose bearer tokens the routes accept.
            ``external_user`` maps each token to a user.
        api_keys: Model of the API keys, a subclass of ``BaseAPIKey``. A request without
            a bearer token then signs in with the key in its ``X-API-Key`` header.
    """

    jwt: JWTConfig
    user_model: Type[Any]
    subject_claim: str = "sub"
    token_type: str = "access"
    active_field: Optional[str] = "is_active"
    tenant_claim: Optional[str] = None
    external_user: Optional[Callable[..., Any]] = None
    external_issuers: Sequence[ExternalIssuer] = ()
    api_keys: Optional[Type[BaseAPIKey]] = None

    def validate_options(self) -> None:
        if self.external_user is not None and not callable(self.external_user):
            raise TypeError("AuthConfig.external_user must be a function.")
        self._validate_issuers()
        if self.api_keys is None:
            return
        if not isinstance(self.api_keys, type) or not issubclass(self.api_keys, BaseAPIKey):
            raise TypeError("AuthConfig.api_keys must be a subclass of BaseAPIKey.")
        if self.tenant_claim is not None:
            raise ValueError(
                "AuthConfig.api_keys cannot be used with tenant_claim: an API key names no tenant."
            )

    def _validate_issuers(self) -> None:
        issuers = tuple(self.external_issuers)
        if not all(isinstance(item, ExternalIssuer) for item in issuers):
            raise TypeError("AuthConfig.external_issuers must contain ExternalIssuer objects.")
        object.__setattr__(self, "external_issuers", issuers)
        if not issuers:
            return
        if self.external_user is None:
            raise ValueError(
                "AuthConfig.external_issuers needs external_user, the function that maps a "
                "verified identity to a user."
            )
        names = [item.issuer for item in issuers]
        if len(set(names)) != len(names):
            raise ValueError("AuthConfig.external_issuers names an issuer more than once.")
        if self.jwt.issuer in names:
            raise ValueError(
                "AuthConfig.external_issuers names the same issuer as JWTConfig.issuer."
            )

    @classmethod
    def from_mapping(
        cls,
        raw: Mapping[str, Any],
        *,
        available_models: Iterable[Type[Any]] = (),
    ) -> "AuthConfig":
        if not isinstance(raw, Mapping):
            raise TypeError("`auth` must be a mapping.")

        data = dict(raw)
        jwt_raw = data.get("jwt")
        if not isinstance(jwt_raw, Mapping):
            raise TypeError("`auth.jwt` must be a mapping.")

        data["jwt"] = JWTConfig.from_mapping(jwt_raw)
        data["user_model"] = _resolve_user_model(
            data.get("user_model"),
            available_models=available_models,
        )
        data["external_issuers"] = tuple(
            ExternalIssuer(**item) if isinstance(item, Mapping) else item
            for item in data.get("external_issuers") or ()
        )
        return cls(**data)
