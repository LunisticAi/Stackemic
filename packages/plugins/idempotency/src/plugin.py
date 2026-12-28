from __future__ import annotations

import hashlib
import json
import math
import time
import uuid
from dataclasses import dataclass
from typing import Any, Mapping

from sqlalchemy import (
    Column,
    Float,
    Integer,
    MetaData,
    String,
    Table,
    Text,
    UniqueConstraint,
    delete,
    select,
    update,
)
from sqlalchemy.exc import IntegrityError
from stackemic.adapters.sdk import to_json_compatible
from stackemic.core.errors import (
    IdempotencyBackendUnavailable,
    IdempotencyKeyConflict,
    IdempotencyKeyRequired,
    IdempotencyRequestInProgress,
    IdempotencyResponseUnavailable,
)
from stackemic.core.execution.contracts import ExecutionResult, RequestPreflightDecision
from stackemic.plugins.sdk import (
    ConfiguredPlugin,
    PluginContext,
    PluginContribution,
    PluginTable,
)

_metadata = MetaData()
_TABLE = Table(
    "stackemic_request_idempotency",
    _metadata,
    Column("id", String(36), primary_key=True),
    Column("project_key", String(255), nullable=False),
    Column("application_id", String(255), nullable=False),
    Column("endpoint_id", String(1024), nullable=False),
    Column("tenant_id", String(255), nullable=False, server_default=""),
    Column("workspace_id", String(255), nullable=False, server_default=""),
    Column("principal_id", String(255), nullable=False, server_default=""),
    Column("idempotency_key", String(255), nullable=False),
    Column("fingerprint", String(64), nullable=False),
    Column("state", String(16), nullable=False),
    Column("lease_token", String(36), nullable=False),
    Column("lease_expires_at", Float, nullable=False),
    Column("expires_at", Float, nullable=False),
    Column("status_code", Integer, nullable=True),
    Column("response_body", Text, nullable=True),
    Column("response_headers", Text, nullable=True),
    Column("created_at", Float, nullable=False),
    Column("updated_at", Float, nullable=False),
    UniqueConstraint(
        "project_key",
        "application_id",
        "endpoint_id",
        "tenant_id",
        "workspace_id",
        "principal_id",
        "idempotency_key",
        name="uq_stackemic_request_idempotency_key",
    ),
)


def idempotency_schema_metadata() -> MetaData:
    result = MetaData()
    _TABLE.to_metadata(result)
    return result


@dataclass(frozen=True)
class _Token:
    row_id: str
    lease_token: str
    ownership: tuple[str, ...]


class Idempotency(ConfiguredPlugin, name="idempotency", frozen=False):
    """Configure durable replay for endpoints declaring ``idempotency=True``."""

    max_response_bytes: int = 1024 * 1024
    ttl_seconds: float = 86400.0
    lease_seconds: float = 30.0

    def validate_options(self) -> None:
        if (
            isinstance(self.max_response_bytes, bool)
            or not isinstance(self.max_response_bytes, int)
            or self.max_response_bytes <= 0
        ):
            raise ValueError("max_response_bytes must be a finite positive integer")
        if (
            isinstance(self.ttl_seconds, bool)
            or not isinstance(self.ttl_seconds, (int, float))
            or not math.isfinite(self.ttl_seconds)
            or self.ttl_seconds <= 0
        ):
            raise ValueError("ttl_seconds must be a finite number greater than 0")
        if (
            isinstance(self.lease_seconds, bool)
            or not isinstance(self.lease_seconds, (int, float))
            or not math.isfinite(self.lease_seconds)
            or self.lease_seconds <= 0
        ):
            raise ValueError("lease_seconds must be a finite number greater than 0")
        self._app: Any | None = None

    @staticmethod
    def _duration(config: Mapping[str, Any], name: str, default: float) -> float:
        value = config.get(name, default)
        if (
            isinstance(value, bool)
            or not isinstance(value, (int, float))
            or not math.isfinite(value)
            or value <= 0
        ):
            raise IdempotencyBackendUnavailable(
                f"Idempotency policy {name} must be a finite number greater than 0."
            )
        return float(value)

    def build(self, ctx: PluginContext) -> PluginContribution:
        self._app = ctx.app
        if ctx.phase == "model":
            return PluginContribution(runtime_build_required=True)
        if not _has_idempotency_declaration(ctx.app, ctx.scope):
            return PluginContribution()
        tables: tuple[PluginTable, ...] = ()
        if getattr(ctx.scope, "kind", "app") == "app":
            tables = (PluginTable(_TABLE, network="local"),)
        return PluginContribution(
            tables=tables,
            request_preflights=(self,),
            forwarded_headers=("Idempotency-Key",),
        )

    def matches(self, route_spec: Any) -> bool:
        return str(getattr(route_spec, "http_method", "")).upper() in {
            "POST",
            "PATCH",
            "PUT",
            "DELETE",
        }

    def _session(self) -> Any:
        runtime = getattr(self._app, "database_runtime", None)
        if runtime is None or not callable(getattr(runtime, "session_local", None)):
            raise IdempotencyBackendUnavailable("Idempotency database is unavailable.")
        return runtime.session_local()  # type: ignore[no-any-return]

    @staticmethod
    def _header(request: Any, name: str) -> str:
        values = getattr(request, "headers", None)
        if isinstance(values, Mapping):
            for key, value in values.items():
                if str(key).lower() == name.lower():
                    return str(value).strip()
        return ""

    @staticmethod
    def _identity(ownership: Any) -> tuple[str, ...]:
        return tuple(
            str(getattr(ownership, field, "") or "")
            for field in (
                "project_key",
                "application_id",
                "endpoint_id",
                "tenant_id",
                "workspace_id",
                "principal_id",
            )
        )

    def _fingerprint(self, route_spec: Any, payload: Mapping[str, Any], ownership: Any) -> str:
        # The executor gives preflights the canonical JSON form of the validated payload.
        encoded = json.dumps(
            {
                "route": str(getattr(route_spec, "http_method", "")),
                "payload": payload,
                "ownership": self._identity(ownership),
            },
            sort_keys=True,
            separators=(",", ":"),
            ensure_ascii=False,
            allow_nan=False,
        ).encode("utf-8")
        return hashlib.sha256(encoded).hexdigest()

    def prepare(
        self,
        request: Any,
        route_spec: Any,
        payload: Mapping[str, Any],
        ownership: Any,
        config: Mapping[str, Any],
    ) -> RequestPreflightDecision:
        key = self._header(
            request.transport_request if request is not None else None, "Idempotency-Key"
        )
        if not key:
            key = self._header(request, "Idempotency-Key")
        if not key:
            raise IdempotencyKeyRequired("Idempotency-Key header is required.")
        if len(key) > 255:
            raise IdempotencyKeyRequired(
                "Idempotency-Key must be at most 255 characters.",
                code="idempotency_key_too_long",
            )
        identity = self._identity(ownership)
        self._validate_scope(identity, config)
        fingerprint = self._fingerprint(route_spec, payload, ownership)
        now = time.time()
        ttl_seconds = self._duration(config, "ttl_seconds", self.ttl_seconds)
        lease_seconds = self._duration(config, "lease_seconds", self.lease_seconds)
        lease_token = str(uuid.uuid4())
        row_id = str(uuid.uuid4())
        session = self._session()
        try:
            values = dict(
                id=row_id,
                project_key=identity[0],
                application_id=identity[1],
                endpoint_id=identity[2],
                tenant_id=identity[3],
                workspace_id=identity[4],
                principal_id=identity[5],
                idempotency_key=key,
                fingerprint=fingerprint,
                state="running",
                lease_token=lease_token,
                lease_expires_at=now + lease_seconds,
                expires_at=now + ttl_seconds,
                created_at=now,
                updated_at=now,
            )
            try:
                session.execute(_TABLE.insert().values(**values))
                session.commit()
            except IntegrityError:
                session.rollback()
                row = (
                    session.execute(select(_TABLE).where(*self._where(identity, key)))
                    .mappings()
                    .first()
                )
                if row is None:
                    raise IdempotencyBackendUnavailable(
                        "Idempotency reservation could not be read."
                    )
                if float(row["expires_at"]) <= now:
                    changed = session.execute(
                        update(_TABLE)
                        .where(
                            _TABLE.c.id == row["id"],
                            _TABLE.c.expires_at <= now,
                        )
                        .values(
                            fingerprint=fingerprint,
                            state="running",
                            lease_token=lease_token,
                            lease_expires_at=now + lease_seconds,
                            expires_at=now + ttl_seconds,
                            status_code=None,
                            response_body=None,
                            response_headers=None,
                            updated_at=now,
                        )
                    )
                    if changed.rowcount != 1:
                        session.rollback()
                        raise IdempotencyRequestInProgress()
                    session.commit()
                    return RequestPreflightDecision(
                        token=_Token(str(row["id"]), lease_token, identity)
                    )
                if str(row["fingerprint"]) != fingerprint:
                    raise IdempotencyKeyConflict(
                        "Idempotency-Key was used for different request data."
                    )
                if str(row["state"]) == "completed":
                    return RequestPreflightDecision(replay=self._replay(row))
                if float(row["lease_expires_at"]) > now:
                    raise IdempotencyRequestInProgress(
                        "Request with this Idempotency-Key is still in progress."
                    )
                changed = session.execute(
                    update(_TABLE)
                    .where(
                        *self._where(identity, key),
                        _TABLE.c.id == row["id"],
                        _TABLE.c.state == "running",
                        _TABLE.c.lease_token == row["lease_token"],
                        _TABLE.c.lease_expires_at <= now,
                    )
                    .values(
                        state="running",
                        lease_token=lease_token,
                        lease_expires_at=now + lease_seconds,
                        updated_at=now,
                    )
                )
                if changed.rowcount != 1:
                    session.rollback()
                    raise IdempotencyRequestInProgress()
                session.commit()
                row_id = str(row["id"])
            return RequestPreflightDecision(token=_Token(row_id, lease_token, identity))
        finally:
            session.close()

    @staticmethod
    def _where(identity: tuple[str, ...], key: str) -> tuple[Any, ...]:
        names = (
            "project_key",
            "application_id",
            "endpoint_id",
            "tenant_id",
            "workspace_id",
            "principal_id",
        )
        return tuple(getattr(_TABLE.c, name) == value for name, value in zip(names, identity)) + (
            _TABLE.c.idempotency_key == key,
        )

    @staticmethod
    def _validate_scope(identity: tuple[str, ...], config: Mapping[str, Any]) -> None:
        scope = str(config.get("scope", "principal") or "principal")
        positions = {"tenant": 3, "workspace": 4, "principal": 5}
        position = positions.get(scope)
        if position is not None and not identity[position]:
            raise IdempotencyKeyRequired(
                f"Idempotency scope '{scope}' requires a verified {scope} identity.",
                code="idempotency_identity_missing",
            )

    def _replay(self, row: Mapping[str, Any]) -> ExecutionResult:
        try:
            body = json.loads(str(row["response_body"] or "null"))
            headers = dict(json.loads(str(row["response_headers"] or "{}")))
        except (TypeError, ValueError) as exc:
            raise IdempotencyBackendUnavailable("Stored idempotency response is invalid.") from exc
        headers["Idempotency-Key"] = str(row["idempotency_key"])
        headers["Idempotency-Replayed"] = "true"
        return ExecutionResult(status=int(row["status_code"] or 200), data=body, headers=headers)

    def complete(
        self,
        token: _Token,
        result: ExecutionResult,
        *,
        session: Any | None = None,
    ) -> None:
        """Store the response for replay.

        The record joins the handler transaction when ``session`` is given, so a
        failure here rolls the mutation back too.
        """
        body, encoded_headers = self._encode_response(result)
        owned = session or self._session()
        own_session = session is None
        try:
            query = (
                update(_TABLE)
                .where(
                    _TABLE.c.id == token.row_id,
                    _TABLE.c.lease_token == token.lease_token,
                    _TABLE.c.state == "running",
                )
                .values(
                    state="completed",
                    status_code=int(result.status),
                    response_body=body,
                    response_headers=encoded_headers,
                    updated_at=time.time(),
                )
            )
            changed = owned.execute(query)
            if getattr(changed, "rowcount", 0) != 1:
                raise IdempotencyBackendUnavailable(
                    "Idempotency reservation ownership was lost before completion."
                )
            if own_session:
                owned.commit()
        finally:
            if own_session:
                owned.close()

    def _encode_response(self, result: ExecutionResult) -> tuple[str, str]:
        # Same conversion as the HTTP response encoder, so a replay sends the same JSON.
        try:
            body = json.dumps(
                to_json_compatible(result.data),
                ensure_ascii=False,
                separators=(",", ":"),
                allow_nan=False,
            )
            headers = {
                str(k): str(v)
                for k, v in result.headers.items()
                if str(k).lower()
                in {"content-type", "etag", "location", "cache-control", "x-request-id"}
            }
            encoded_headers = json.dumps(headers, separators=(",", ":"))
        except (TypeError, ValueError) as exc:
            raise IdempotencyResponseUnavailable(
                "Response cannot be stored for idempotency replay."
            ) from exc
        if len(body.encode("utf-8")) + len(encoded_headers.encode("utf-8")) > int(
            self.max_response_bytes
        ):
            raise IdempotencyResponseUnavailable(
                "Response exceeds idempotency replay size limit.",
                code="idempotency_response_too_large",
            )
        return body, encoded_headers

    def abort(self, token: _Token, error: BaseException | None = None) -> None:
        session = self._session()
        try:
            session.execute(
                delete(_TABLE).where(
                    _TABLE.c.id == token.row_id,
                    _TABLE.c.lease_token == token.lease_token,
                    _TABLE.c.state == "running",
                )
            )
            session.commit()
        finally:
            session.close()


def _has_idempotency_declaration(app: Any, scope: Any) -> bool:
    target_scope = str(getattr(scope, "id", "app") or "app")
    for stack in tuple(getattr(app, "_stacks", ()) or ()):
        stack_scope = str(getattr(stack, "_stack_scope_id", "") or "")
        if getattr(scope, "kind", "app") == "stack" and stack_scope != target_scope:
            continue
        models = (*tuple(getattr(stack, "get_models", lambda: ())() or ()), stack)
        seen: set[int] = set()
        for model in models:
            if id(model) in seen:
                continue
            seen.add(id(model))
            methods: Mapping[str, Any] = getattr(model, "get_http_methods", lambda: {})() or {}
            for method in methods.values():
                metadata = method.get("metadata", {}) if isinstance(method, dict) else {}
                policies = metadata.get("policies", {}) if isinstance(metadata, dict) else {}
                config = policies.get("idempotency") if isinstance(policies, dict) else None
                if isinstance(config, dict) and bool(config.get("enabled")):
                    return True
    return False


__all__ = ["Idempotency", "idempotency_schema_metadata"]
