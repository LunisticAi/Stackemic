"""Credential discovery and value/byte redaction primitives."""

from __future__ import annotations

import json
import re
from collections.abc import Mapping
from typing import Any
from urllib.parse import quote, quote_plus, unquote

from stackemic.core.contracts.workspace import WORKSPACE_PATH_HEADERS
from stackemic.core.errors import StackemicError

REDACTED_CREDENTIAL = "[REDACTED]"
_MAX_GENERATED_SECRET_VARIANTS = 16
_MAX_GENERATED_SECRET_LENGTH = 65_536

_NON_CREDENTIAL_HEADERS = {
    *WORKSPACE_PATH_HEADERS,
    "accept",
    "accept-encoding",
    "accept-language",
    "baggage",
    "cache-control",
    "connection",
    "content-length",
    "content-type",
    "host",
    "idempotency-key",
    "last-event-id",
    "mcp-protocol-version",
    "mcp-session-id",
    "origin",
    "pragma",
    "referer",
    "traceparent",
    "tracestate",
    "transfer-encoding",
    "upgrade",
    "user-agent",
    "x-forwarded-for",
    "x-forwarded-host",
    "x-forwarded-proto",
    "x-request-id",
}
_AUTH_SCHEMES = {
    "apikey",
    "basic",
    "bearer",
    "digest",
    "hoba",
    "mutual",
    "negotiate",
    "oauth",
    "scram-sha-1",
    "scram-sha-256",
    "vapid",
}


def credential_values_from_headers(
    headers: Mapping[str, Any] | None,
) -> tuple[str, ...]:
    """Extract opaque credentials without relying on conventional header names."""

    if not isinstance(headers, Mapping):
        return ()
    values: set[str] = set()
    for raw_name, raw_value in headers.items():
        name = str(raw_name).strip().lower()
        value = str(raw_value).strip()
        if not value:
            continue
        scheme_parts = re.split(r"\s+", value, maxsplit=1)
        scheme_credential = (
            len(scheme_parts) == 2
            and scheme_parts[0].lower() in _AUTH_SCHEMES
            and bool(scheme_parts[1].strip())
        )
        if name in _NON_CREDENTIAL_HEADERS and not scheme_credential:
            continue
        _add_secret_variants(values, value)
        if scheme_credential:
            _add_secret_variants(values, scheme_parts[1].strip())
        if name in {"cookie", "set-cookie"}:
            for part in value.split(";"):
                _, equals, cookie_value = part.strip().partition("=")
                if equals and cookie_value:
                    _add_secret_variants(values, cookie_value)
    return tuple(sorted(values, key=lambda item: (-len(item), item)))


def request_credential_values(request: Any | None) -> tuple[str, ...]:
    """Return request-local credentials from explicit state and request headers."""

    values: set[str] = set()
    state = getattr(request, "state", None)
    if isinstance(state, Mapping):
        explicit = state.get("stackemic_secret_values", ())
    else:
        explicit = getattr(state, "stackemic_secret_values", ()) if state is not None else ()
    if isinstance(explicit, (tuple, list, set, frozenset)):
        for value in explicit:
            _add_secret_variants(values, str(value))

    scope = getattr(request, "scope", None)
    if isinstance(scope, Mapping):
        scope_state = scope.get("state")
        if isinstance(scope_state, Mapping):
            explicit_scope = scope_state.get("stackemic_secret_values", ())
            if isinstance(explicit_scope, (tuple, list, set, frozenset)):
                for value in explicit_scope:
                    _add_secret_variants(values, str(value))

    values.update(credential_values_from_headers(getattr(request, "headers", None)))
    return tuple(sorted(values, key=lambda item: (-len(item), item)))


def redact_credentials(text: Any, secrets: tuple[str, ...]) -> str:
    rendered = str(text)
    for secret in secrets:
        if len(secret) >= 4:
            rendered = rendered.replace(secret, REDACTED_CREDENTIAL)
        elif secret:
            rendered = re.sub(
                rf"(?<![\w]){re.escape(secret)}(?![\w])",
                REDACTED_CREDENTIAL,
                rendered,
            )
    return rendered


def _credential_byte_patterns(
    secrets: tuple[str, ...],
    encoding: str,
) -> tuple[tuple[bytes, bool], ...]:
    patterns: set[tuple[bytes, bool]] = set()
    for secret in secrets:
        for candidate_encoding in {encoding, "utf-8"}:
            try:
                encoded = secret.encode(candidate_encoding)
            except (LookupError, UnicodeEncodeError):
                continue
            if encoded:
                patterns.add((encoded, len(secret) < 4))
    return tuple(sorted(patterns, key=lambda item: (-len(item[0]), item[0], item[1])))


def _redact_credential_bytes(
    value: bytes,
    patterns: tuple[tuple[bytes, bool], ...],
) -> bytes:
    rendered = value
    replacement = REDACTED_CREDENTIAL.encode("ascii")
    for pattern, requires_boundary in patterns:
        if requires_boundary:
            rendered = re.sub(
                rb"(?<![\w])" + re.escape(pattern) + rb"(?![\w])",
                replacement,
                rendered,
            )
        else:
            rendered = rendered.replace(pattern, replacement)
    return rendered


def _is_word_byte(value: int | None) -> bool:
    return bool(
        value is not None
        and (
            ord("0") <= value <= ord("9")
            or ord("A") <= value <= ord("Z")
            or ord("a") <= value <= ord("z")
            or value == ord("_")
        )
    )


def _add_secret_variants(values: set[str], value: str) -> None:
    if not value:
        return
    decoded = unquote(value)
    base_values = tuple(dict.fromkeys(candidate for candidate in (value, decoded) if candidate))
    candidates: set[str] = set(base_values)
    for base in base_values:
        candidates.update(
            {
                json.dumps(base, ensure_ascii=False)[1:-1],
                json.dumps(base, ensure_ascii=True)[1:-1],
                repr(base),
                ascii(base),
                base.encode("unicode_escape").decode("ascii"),
                quote(base, safe=""),
                quote_plus(base, safe=""),
            }
        )
    generated = [
        candidate
        for candidate in sorted(candidates, key=lambda item: (-len(item), item))
        if candidate in base_values or len(candidate) <= _MAX_GENERATED_SECRET_LENGTH
    ]
    values.update(generated[:_MAX_GENERATED_SECRET_VARIANTS])


def _redact_value(
    value: Any,
    secrets: tuple[str, ...],
    *,
    render_objects: bool = False,
) -> Any:
    """Redact credentials inside a value while keeping its container types.

    With ``render_objects``, other leaf objects keep their identity unless their
    ``str`` or ``repr`` rendering contains a credential; such a leaf becomes its
    redacted ``repr``, because a later renderer would otherwise write it.
    """

    if not secrets:
        return value
    if isinstance(value, str):
        return redact_credentials(value, secrets)
    if isinstance(value, bytes):
        return _redact_credential_bytes(
            value,
            _credential_byte_patterns(secrets, "utf-8"),
        )
    if isinstance(value, Mapping):
        return {
            _redact_value(key, secrets, render_objects=render_objects): _redact_value(
                item, secrets, render_objects=render_objects
            )
            for key, item in value.items()
        }
    if isinstance(value, tuple):
        return tuple(_redact_value(item, secrets, render_objects=render_objects) for item in value)
    if isinstance(value, list):
        return [_redact_value(item, secrets, render_objects=render_objects) for item in value]
    if isinstance(value, set):
        return {_redact_value(item, secrets, render_objects=render_objects) for item in value}
    if isinstance(value, frozenset):
        return frozenset(
            _redact_value(item, secrets, render_objects=render_objects) for item in value
        )
    if render_objects:
        return _redact_rendered_object(value, secrets)
    return value


def _redact_rendered_object(value: Any, secrets: tuple[str, ...]) -> Any:
    if value is None or isinstance(value, (bool, int, float)):
        return value
    try:
        renderings = (str(value), repr(value))
    except Exception:
        return value
    if all(redact_credentials(rendered, secrets) == rendered for rendered in renderings):
        return value
    return redact_credentials(renderings[1], secrets)


def redact_request_text(request: Any | None, text: Any) -> str:
    return redact_credentials(text, request_credential_values(request))


def redact_request_value(request: Any | None, value: Any) -> Any:
    """Recursively redact credentials from serializable errors and output."""

    return _redact_value(value, request_credential_values(request))


def redact_request_error(
    request: Any | None,
    error: StackemicError,
) -> StackemicError:
    """Clone a normalized error while retaining its concrete HTTP error class."""

    secrets = request_credential_values(request)
    if not secrets:
        return error
    # copy.copy reconstructs exceptions with args; keyword-only and no-arg error
    # constructors cannot accept their stored message as a positional argument.
    sanitized = type(error).__new__(type(error))
    sanitized.args = tuple(_redact_value(argument, secrets) for argument in error.args)
    for name, value in vars(error).items():
        setattr(sanitized, name, _redact_value(value, secrets))
    return sanitized
