"""Request-local application identity carried through installed transports."""

from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass, field
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Literal, Mapping

from stackemic.security.files import read_private_file
from stackemic.transport.headers import CaseInsensitiveHeaders

ApplicationInvocationProvenance = Literal["direct-cli", "installed-cli", "installed-mcp"]

_HEADER_NAME = re.compile(r"^[!#$%&'*+\-.^_`|~0-9A-Za-z]+$")
_MAX_CONTEXT_BYTES = 64 * 1024
_MAX_HEADER_COUNT = 128
_MAX_HEADER_NAME_BYTES = 256
_MAX_HEADER_VALUE_BYTES = 8 * 1024
_MAX_REQUEST_ID_BYTES = 1024
_RUNTIME_CONTROL_HEADER = "x-stackemic-runtime-token"
_FORBIDDEN_TRANSPORT_HEADERS = {
    _RUNTIME_CONTROL_HEADER,
    "connection",
    "content-length",
    "host",
    "last-event-id",
    "mcp-protocol-version",
    "mcp-session-id",
    "proxy-authorization",
    "proxy-connection",
    "te",
    "trailer",
    "transfer-encoding",
    "upgrade",
    "x-request-id",
}
APPLICATION_CONTEXT_ENVIRONMENT_KEYS = (
    "STACKEMIC_APPLICATION_CONTEXT_FILE",
    "STACKEMIC_APPLICATION_CONTEXT_FD",
)
_CONTEXT_FILE_ENV, _CONTEXT_FD_ENV = APPLICATION_CONTEXT_ENVIRONMENT_KEYS


@dataclass(frozen=True)
class CliInvocationProvenance:
    provenance: ApplicationInvocationProvenance
    request_id: str | None


@dataclass(frozen=True)
class RuntimeInvocationCapability:
    """Trusted provenance minted after runtime-control authentication."""

    runtime_id: str
    app_name: str
    server: str
    request_id: str
    provenance: Literal["installed-mcp"] = "installed-mcp"


class ApplicationTransportRequest:
    """Small mutable request object consumed by application policy resolvers."""

    transport = "cli"

    def __init__(
        self,
        *,
        headers: Mapping[str, str],
        request_id: str | None,
        provenance: ApplicationInvocationProvenance,
    ) -> None:
        self.headers = CaseInsensitiveHeaders(headers)
        self.request_id = request_id
        self.method = "CLI"
        self.url = "cli://stackemic"
        self.client = None
        self.state = SimpleNamespace(
            user=None,
            request_id=request_id,
            stackemic_cli=CliInvocationProvenance(
                provenance=provenance,
                request_id=request_id,
            ),
        )


@dataclass(frozen=True)
class ApplicationInvocationContext:
    """Credentials and identity metadata for one application invocation.

    Only transport headers and a request identifier cross the application-runtime
    control boundary. Principal objects, roles, permissions, and mutable request
    state are deliberately reconstructed by the application's own auth policy.
    """

    headers: Mapping[str, str] = field(default_factory=dict)
    request_id: str | None = None
    provenance: ApplicationInvocationProvenance = "direct-cli"

    def __post_init__(self) -> None:
        if not isinstance(self.headers, Mapping):
            raise ValueError("Application context headers must be a mapping.")
        raw_headers = dict(self.headers)
        if len(raw_headers) > _MAX_HEADER_COUNT:
            raise ValueError("Application context contains too many headers.")
        normalized: dict[str, str] = {}
        context_bytes = 0
        for raw_name, raw_value in raw_headers.items():
            if not isinstance(raw_name, str) or not isinstance(raw_value, str):
                raise ValueError("Application context header names and values must be strings.")
            name = raw_name.strip().lower()
            value = raw_value
            if not name or _HEADER_NAME.fullmatch(name) is None:
                raise ValueError("Application context contains an invalid header name.")
            if len(name.encode("ascii")) > _MAX_HEADER_NAME_BYTES:
                raise ValueError("Application context contains an oversized header name.")
            if name in normalized:
                raise ValueError("Application context contains duplicate case-insensitive headers.")
            if name in _FORBIDDEN_TRANSPORT_HEADERS:
                raise ValueError(f"Application context cannot override transport header '{name}'.")
            if not _is_http_header_value(value):
                raise ValueError("Application context contains an invalid header value.")
            value_bytes = len(value.encode("ascii"))
            if value_bytes > _MAX_HEADER_VALUE_BYTES:
                raise ValueError("Application context contains an oversized header value.")
            context_bytes += len(name.encode("ascii")) + value_bytes
            normalized[name] = value
        if context_bytes > _MAX_CONTEXT_BYTES:
            raise ValueError("Application context headers exceed the 64 KiB limit.")
        request_id = self.request_id
        if request_id is not None:
            if not isinstance(request_id, str):
                raise ValueError("Application context request identifier must be a string.")
            request_id = request_id.strip()
            if (
                not request_id
                or not _is_http_header_value(request_id)
                or len(request_id.encode("ascii")) > _MAX_REQUEST_ID_BYTES
            ):
                raise ValueError("Application context contains an invalid request identifier.")
        if self.provenance not in {"direct-cli", "installed-cli", "installed-mcp"}:
            raise ValueError("Application context contains an invalid provenance.")
        object.__setattr__(self, "headers", CaseInsensitiveHeaders(normalized))
        object.__setattr__(self, "request_id", request_id)

    def to_payload(self) -> dict[str, Any]:
        """Serialize only application credentials, never transport provenance."""

        payload: dict[str, Any] = {"headers": dict(self.headers)}
        if self.request_id is not None:
            payload["request_id"] = self.request_id
        return payload

    @classmethod
    def from_payload(
        cls,
        payload: Mapping[str, Any] | None,
        *,
        provenance: ApplicationInvocationProvenance,
    ) -> "ApplicationInvocationContext":
        if payload is None:
            return cls(provenance=provenance)
        if not isinstance(payload, Mapping):
            raise ValueError("Application context must be a JSON object.")
        unknown = set(payload) - {"headers", "request_id"}
        if unknown:
            raise ValueError("Application context may contain only headers and request_id.")
        raw_headers = payload.get("headers", {})
        if not isinstance(raw_headers, Mapping):
            raise ValueError("Application context headers must be a JSON object.")
        return cls(
            headers=dict(raw_headers),
            request_id=(payload["request_id"] if payload.get("request_id") is not None else None),
            provenance=provenance,
        )

    def build_transport_request(self) -> ApplicationTransportRequest:
        return ApplicationTransportRequest(
            headers=self.headers,
            request_id=self.request_id,
            provenance=self.provenance,
        )


def load_application_invocation_context(
    *,
    provenance: ApplicationInvocationProvenance,
    environ: Mapping[str, str] | None = None,
) -> ApplicationInvocationContext:
    """Load a credential context from one protected file or inherited descriptor."""

    environment = os.environ if environ is None else environ
    raw_path = str(environment.get(_CONTEXT_FILE_ENV, "") or "").strip()
    raw_fd = str(environment.get(_CONTEXT_FD_ENV, "") or "").strip()
    if raw_path and raw_fd:
        raise RuntimeError(f"Set only one of {_CONTEXT_FILE_ENV} or {_CONTEXT_FD_ENV}.")
    if not raw_path and not raw_fd:
        return ApplicationInvocationContext(provenance=provenance)

    if raw_path:
        raw = read_private_file(
            Path(raw_path),
            max_bytes=_MAX_CONTEXT_BYTES,
            subject="application context",
        )
    else:
        try:
            descriptor = int(raw_fd)
            if descriptor < 0:
                raise ValueError
        except ValueError as exc:
            raise RuntimeError(
                f"{_CONTEXT_FD_ENV} must contain a non-negative file descriptor."
            ) from exc
        try:
            with os.fdopen(os.dup(descriptor), "rb") as handle:
                raw = handle.read(_MAX_CONTEXT_BYTES + 1)
        except OSError as exc:
            raise RuntimeError("Unable to read the application context descriptor.") from exc

    if len(raw) > _MAX_CONTEXT_BYTES:
        raise RuntimeError("The application context exceeds the 64 KiB limit.")
    try:
        payload = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise RuntimeError("The application context is not valid UTF-8 JSON.") from exc
    try:
        return ApplicationInvocationContext.from_payload(payload, provenance=provenance)
    except ValueError as exc:
        raise RuntimeError(str(exc)) from exc


def runtime_invocation_capability(request: Any) -> RuntimeInvocationCapability | None:
    state = getattr(request, "state", None)
    if state is None:
        return None
    if isinstance(state, Mapping):
        value = state.get("stackemic_runtime_capability")
    else:
        value = getattr(state, "stackemic_runtime_capability", None)
    return value if isinstance(value, RuntimeInvocationCapability) else None


def _is_http_header_value(value: str) -> bool:
    try:
        value.encode("ascii")
    except UnicodeEncodeError:
        return False
    return all(character == "\t" or 0x20 <= ord(character) <= 0x7E for character in value)


__all__ = [
    "ApplicationInvocationContext",
    "ApplicationInvocationProvenance",
    "APPLICATION_CONTEXT_ENVIRONMENT_KEYS",
    "ApplicationTransportRequest",
    "CliInvocationProvenance",
    "RuntimeInvocationCapability",
    "load_application_invocation_context",
    "runtime_invocation_capability",
]
