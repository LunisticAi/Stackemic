"""Session-backed auth resolver for Stackemic policy pipeline."""

from __future__ import annotations

from datetime import timedelta
from functools import partial
from typing import Any, Dict, Optional

from sqlalchemy import inspect as sa_inspect
from sqlalchemy import select
from stackemic.core.identity.tenancy import current_tenant, normalize_tenant, set_current_tenant
from stackemic.core.session import Session
from stackemic.databases.pool import run_off_serving_loop
from stackemic.transport.request import (
    VerifiedIdentity,
    carries_trusted_principal,
    verified_identity,
)

from .config import AuthConfig
from .context import reset_current_user, set_current_user
from .providers.external import ExternalIssuers
from .providers.jwt import JWTProvider
from .subject import subject_identity
from .utils import api_key_locator, token_version_of

_API_KEY_HEADER = "x-api-key"


class SessionAuthResolver:
    """Resolve authenticated users in the policy phase using `Session`."""

    # A coding agent keeps its credential for a long time. A password change raises
    # ``token_version`` and a deactivated account is refused, so both revoke it earlier.
    # ``stackemic mcp`` reads this value from the auth runtime with ``getattr``.
    AGENT_CREDENTIAL_LIFETIME = timedelta(days=365)

    def __init__(self, config: AuthConfig) -> None:
        self._config = config
        self._jwt_provider = JWTProvider(config.jwt)
        self._external_issuers = ExternalIssuers(config.external_issuers)

    def issue_headers(self, account: str | None) -> dict[str, str]:
        """Credential headers that act as one active user, for an agent on this machine."""
        config = self._config
        if config.tenant_claim is not None or config.token_type != "access":
            raise LookupError(
                "This application has tenants or its own token type. Give the server a "
                "credential function: api.fastmcp.server(credential=...)."
            )
        user = self._agent_user(account)
        key = sa_inspect(user).identity[0]
        token = self._jwt_provider.create_access_token(
            {config.subject_claim: str(key)},
            self.AGENT_CREDENTIAL_LIFETIME,
            token_version=token_version_of(user),
        )
        return {"Authorization": f"Bearer {token}"}

    def _agent_user(self, account: str | None) -> Any:
        """The active user that ``account`` names, or the only active one."""
        model = self._config.user_model
        active = self._config.active_field
        if active and not hasattr(model, active):
            active = None
        if account is None:
            statement = select(model).limit(2)
            if active:
                statement = statement.where(getattr(model, active))
            users = Session.execute(statement).scalars().all()
            if not users:
                raise LookupError(
                    "The application has no active user. Create one, then run the command again."
                )
            if len(users) > 1:
                raise LookupError(
                    "The application has several active users. Name one with --user ACCOUNT."
                )
            return users[0]
        user = self._user_of(model, account)
        if user is None or (active and not getattr(user, active)):
            raise LookupError("No active user has this account.")
        return user

    @staticmethod
    def _user_of(model: Any, account: str) -> Any:
        """The user whose email is ``account``; without emails, the one with this primary key."""
        if hasattr(model, "email"):
            return Session.execute(select(model).where(model.email == account)).scalar_one_or_none()
        try:
            key = sa_inspect(model).primary_key[0].type.python_type(account)
        except (ValueError, TypeError, NotImplementedError):
            return None
        return Session.get(model, key)

    async def resolve(self, _spec: Any, request: Any, _policy: Dict[str, Any]) -> None:
        """Resolve the principal of the request from its credential and bind auth context."""
        if request is None or getattr(request, "transport", None) == "peer":
            # A peer call carries the principal that its node certificate proved.
            return
        if carries_trusted_principal(request):
            await self._bind_trusted_principal(request)
            return
        previous_user = self._request_state_value(request, "user")
        previous_tenant = self._request_state_value(request, "tenant_id")
        previous_current_tenant = current_tenant()
        identity = verified_identity(request) if self._config.external_user is not None else None
        # An auth provider already verified an external token: its bearer is not read here.
        bearer = "" if identity else self._extract_bearer_token(request)
        if identity is None:
            identity = await self._external_issuers.identity(bearer)
        claims = dict(identity.claims) if identity else self._verified_claims(bearer)
        tenant = self._tenant_from_claims(claims)
        set_current_tenant(tenant)
        try:
            if tenant is not None:
                Session.enforce_tenant()
            user = None
            if self._config.tenant_claim is None or tenant is not None:
                if identity:
                    user = await self._resolve_external_user(identity)
                elif bearer:
                    user = await self._resolve_user(claims)
                else:
                    user = await self._resolve_api_key_user(request)
        except BaseException:
            set_current_tenant(previous_current_tenant)
            self._set_request_tenant(request, previous_tenant)
            self._set_request_user(request, previous_user)
            raise
        if user is None:
            set_current_tenant(None)
            tenant = None
        self._set_request_user(request, user)
        self._set_request_tenant(request, tenant)
        user_token = set_current_user(user)
        try:
            self._push_request_auth_frame(
                request,
                (
                    user_token,
                    previous_user,
                    previous_tenant,
                    previous_current_tenant,
                ),
            )
        except BaseException:
            reset_current_user(user_token)
            raise

    async def _bind_trusted_principal(self, request: Any) -> None:
        """Bind the principal that the transport proved, with no token to verify."""

        principal = self._request_state_value(request, "user")
        tenant = current_tenant()
        if self._config.tenant_claim is not None and tenant is None:
            self._set_request_user(request, None)
            return
        if tenant is not None:
            Session.enforce_tenant()
        user_token = set_current_user(principal)
        try:
            self._push_request_auth_frame(
                request,
                (
                    user_token,
                    principal,
                    self._request_state_value(request, "tenant_id"),
                    tenant,
                ),
            )
        except BaseException:
            reset_current_user(user_token)
            raise

    def cleanup(self, _spec: Any, request: Any, _policy: Dict[str, Any]) -> None:
        """Clear request auth context at end of request."""
        frame = self._pop_request_auth_frame(request)
        if frame is None:
            return
        token, previous_user, previous_tenant, previous_current_tenant = frame
        self._set_request_user(request, previous_user)
        self._set_request_tenant(request, previous_tenant)
        from stackemic.runtime.serve.execution.scope import current_execution_scope

        if current_execution_scope() is None or previous_current_tenant is not None:
            set_current_tenant(previous_current_tenant)
        reset_current_user(token)

    async def _resolve_user(self, claims: Optional[Dict[str, Any]]) -> Optional[Any]:
        if not claims:
            return None

        subject = subject_identity(self._config.user_model, claims.get(self._config.subject_claim))
        if subject is None:
            return None

        # A synchronous session reads in a worker thread: a full pool never blocks the loop.
        user = await Session.aget(self._config.user_model, subject)
        if user is None:
            return None
        if claims.get("tv") != token_version_of(user):
            return None
        return self._active(user)

    async def _resolve_external_user(self, identity: VerifiedIdentity) -> Optional[Any]:
        external_user = self._config.external_user
        if external_user is None or not identity.subject:
            return None
        user = await run_off_serving_loop(partial(external_user, identity))
        if user is None:
            return None
        if not isinstance(user, self._config.user_model):
            raise TypeError(
                f"AuthConfig.external_user must return a {self._config.user_model.__name__} "
                f"or None, not {type(user).__name__}."
            )
        return self._active(user)

    async def _resolve_api_key_user(self, request: Any) -> Optional[Any]:
        """The owner of the API key in the request. Reads only: a check never writes."""
        model = self._config.api_keys
        raw_key = self._header(request, _API_KEY_HEADER) if model is not None else ""
        if model is None or not raw_key:
            return None
        try:
            locator = api_key_locator(raw_key)
        except ValueError:
            return None
        statement = select(model).where(model.key_locator == locator)
        rows = await run_off_serving_loop(partial(Session.execute, statement))
        key = rows.scalars().first()
        if key is None or not key.verify_key(raw_key) or not key.is_valid():
            return None
        user = await Session.aget(self._config.user_model, key.user_id)
        return self._active(user) if user is not None else None

    def _active(self, user: Any) -> Optional[Any]:
        active_field = self._config.active_field
        if active_field and hasattr(user, active_field):
            if not bool(getattr(user, active_field)):
                return None
        return user

    def _verified_claims(self, token: str) -> Optional[Dict[str, Any]]:
        if not token:
            return None
        return self._jwt_provider.verify_token(
            token,
            token_type=self._config.token_type,
        )

    def _tenant_from_claims(self, claims: Optional[Dict[str, Any]]) -> Optional[str]:
        claim = self._config.tenant_claim
        if claim is None:
            return None
        if not claims or claim not in claims:
            return None
        try:
            return normalize_tenant(claims[claim])
        except ValueError:
            return None

    @staticmethod
    def _header(request: Any, name: str) -> str:
        try:
            value = request.headers.get(name, "")
        except (AttributeError, TypeError):
            return ""
        return value if isinstance(value, str) else ""

    @classmethod
    def _extract_bearer_token(cls, request: Any) -> str:
        auth_header = cls._header(request, "authorization")
        if not auth_header.lower().startswith("bearer "):
            return ""
        return auth_header[7:].strip()

    @staticmethod
    def _set_request_user(request: Any, user: Any) -> None:
        if request is None:
            return
        state = getattr(request, "state", None)
        if state is None:
            raise RuntimeError("Request object must expose `state` for auth context binding.")
        try:
            setattr(state, "user", user)
        except AttributeError as exc:
            raise RuntimeError("Failed to bind auth user on request.state.") from exc
        try:
            setattr(request, "user", user)
        except AttributeError:
            # Starlette's request.user can be read-only depending on middleware stack.
            return

    @staticmethod
    def _set_request_tenant(request: Any, tenant: Optional[str]) -> None:
        if request is None:
            return
        state = getattr(request, "state", None)
        if state is None:
            raise RuntimeError("Request object must expose `state` for tenant binding.")
        setattr(state, "tenant_id", tenant)

    @staticmethod
    def _push_request_auth_frame(request: Any, frame: Any) -> None:
        state = getattr(request, "state", None)
        if state is None:
            raise RuntimeError("Request object must expose `state` for auth context binding.")
        tokens = getattr(state, "_stackemic_auth_user_tokens", None)
        if tokens is None:
            tokens = []
            setattr(state, "_stackemic_auth_user_tokens", tokens)
        tokens.append(frame)

    @staticmethod
    def _pop_request_auth_frame(request: Any) -> Any:
        state = getattr(request, "state", None)
        if state is None:
            return None
        tokens = getattr(state, "_stackemic_auth_user_tokens", None)
        if not tokens:
            return None
        token = tokens.pop()
        if not tokens:
            delattr(state, "_stackemic_auth_user_tokens")
        return token

    @staticmethod
    def _request_state_value(request: Any, name: str) -> Any:
        state = getattr(request, "state", None)
        if state is None:
            return None
        return getattr(state, name, None)
