from __future__ import annotations

import hmac
import ipaddress
import os
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from typing import Any, Literal, cast
from urllib.parse import urlsplit

RuntimeModeInput = Literal["auto", "dev", "prod"]
ResolvedRuntimeMode = Literal["dev", "prod"]

_MODE_VALUES = ("auto", "dev", "prod")
_TOOL_PROFILE_VALUES = ("auto", "dev", "prod")
_ENV_KEYS = ("STACKEMIC_MODE", "STACKEMIC_ENV", "APP_ENV", "ENV")
_CI_KEYS = ("CI", "GITHUB_ACTIONS", "PYTEST_CURRENT_TEST")
_DEV_ENV_VALUES = {"dev", "development", "local"}
_PROD_ENV_VALUES = {"prod", "production", "staging", "stage", "ci", "test"}
_RUNTIME_TOOLS_KEYS = {"devtools", "health", "loopback", "tokens"}
_LEGACY_RUNTIME_TOOLS_KEYS = {
    "enabled",
    "expose_" + "health",
    "expose_" + "devtools",
    "allow_" + "loopback",
    "bearer_" + "tokens",
}
_LOOPBACK_HOSTS = {"localhost", "testclient", "testserver"}
_PROXY_EVIDENCE_HEADERS = (
    "forwarded",
    "via",
    "x-client-ip",
    "x-forwarded-for",
    "x-real-ip",
)


@dataclass(frozen=True)
class RuntimeToolsConfig:
    health: bool = False
    devtools: bool = False
    loopback: bool = False
    tokens: tuple[str, ...] = ()


DEFAULT_RUNTIME_TOOL_PROFILES: dict[ResolvedRuntimeMode, RuntimeToolsConfig] = {
    "dev": RuntimeToolsConfig(
        devtools=True,
        health=True,
        loopback=True,
        tokens=(),
    ),
    "prod": RuntimeToolsConfig(
        devtools=False,
        health=False,
        loopback=False,
        tokens=(),
    ),
}


def _truthy_env(value: str | None) -> bool:
    return bool(str(value or "").strip())


def detect_runtime_mode(environ: Mapping[str, str] | None = None) -> ResolvedRuntimeMode:
    env = os.environ if environ is None else environ
    if any(_truthy_env(env.get(key)) for key in _CI_KEYS):
        return "prod"
    for key in _ENV_KEYS:
        raw_value = str(env.get(key, "") or "").strip()
        if not raw_value:
            continue
        value = raw_value.lower()
        if value in _DEV_ENV_VALUES:
            return "dev"
        if value in _PROD_ENV_VALUES:
            return "prod"
        raise ValueError(f"Unknown runtime environment value for {key}: {raw_value}")
    return "prod"


def normalize_runtime_mode(
    mode: str = "auto",
    *,
    environ: Mapping[str, str] | None = None,
) -> ResolvedRuntimeMode:
    if mode not in _MODE_VALUES:
        raise ValueError("mode must be one of: auto, dev, prod")
    if mode == "auto":
        return detect_runtime_mode(environ)
    return cast(ResolvedRuntimeMode, mode)


def _normalize_tokens(value: Any, *, path: str) -> tuple[str, ...]:
    if isinstance(value, (str, bytes)) or not isinstance(value, Iterable):
        raise TypeError(f"{path} must be an iterable of non-empty strings.")
    tokens: list[str] = []
    for token in value:
        if not isinstance(token, str) or not token:
            raise TypeError(f"{path} must be an iterable of non-empty strings.")
        tokens.append(token)
    return tuple(tokens)


def _profile_from_branch(
    mode: ResolvedRuntimeMode,
    branch: Mapping[str, Any] | None,
) -> RuntimeToolsConfig:
    base = DEFAULT_RUNTIME_TOOL_PROFILES[mode]
    if branch is None:
        return base
    keys = set(branch)
    unknown = keys - _RUNTIME_TOOLS_KEYS
    legacy = keys & _LEGACY_RUNTIME_TOOLS_KEYS
    if unknown or legacy:
        got = sorted(unknown | legacy)
        raise TypeError(f"runtime_tools.{mode} only accepts {_RUNTIME_TOOLS_KEYS} keys; got {got}")

    values: dict[str, Any] = {
        "devtools": base.devtools,
        "health": base.health,
        "loopback": base.loopback,
        "tokens": base.tokens,
    }
    for key in ("devtools", "health", "loopback"):
        if key in branch:
            value = branch[key]
            if not isinstance(value, bool):
                raise TypeError(f"runtime_tools.{mode}.{key} must be a bool.")
            values[key] = value
    if "tokens" in branch:
        values["tokens"] = _normalize_tokens(branch["tokens"], path=f"runtime_tools.{mode}.tokens")
    return RuntimeToolsConfig(**values)


def normalize_runtime_tools(
    runtime_tools: str | Mapping[str, Mapping[str, object]] | None,
    *,
    mode: ResolvedRuntimeMode,
) -> RuntimeToolsConfig:
    if runtime_tools is None:
        return DEFAULT_RUNTIME_TOOL_PROFILES[mode]
    if isinstance(runtime_tools, str):
        if runtime_tools not in _TOOL_PROFILE_VALUES:
            raise ValueError("runtime_tools must be one of: auto, dev, prod")
        profile = mode if runtime_tools == "auto" else cast(ResolvedRuntimeMode, runtime_tools)
        return DEFAULT_RUNTIME_TOOL_PROFILES[profile]
    if not isinstance(runtime_tools, Mapping):
        raise TypeError("runtime_tools must be a string, mapping, or None.")

    unknown_modes = set(runtime_tools) - {"dev", "prod"}
    if unknown_modes:
        raise TypeError(
            f"runtime_tools only accepts dev/prod branches; got {sorted(unknown_modes)}"
        )
    branch = runtime_tools.get(mode)
    if branch is not None and not isinstance(branch, Mapping):
        raise TypeError(f"runtime_tools.{mode} must be a mapping.")
    return _profile_from_branch(mode, branch)


def _request_header(request: Any, name: str) -> str:
    try:
        headers = getattr(request, "headers", {})
        value = headers.get(name, "")
        if not value and name.lower() != name:
            value = headers.get(name.lower(), "")
        return str(value or "").strip()
    except Exception:
        return ""


def _is_loopback_hostname(value: str) -> bool:
    hostname = value.strip().lower().rstrip(".")
    if hostname in _LOOPBACK_HOSTS:
        return True
    try:
        return ipaddress.ip_address(hostname).is_loopback
    except ValueError:
        return False


def _host_header_is_loopback(request: Any) -> bool:
    authority = _request_header(request, "host")
    if not authority:
        return True
    try:
        hostname = urlsplit(f"//{authority}").hostname
    except ValueError:
        return False
    return bool(hostname and _is_loopback_hostname(hostname))


def _request_has_proxy_evidence(request: Any) -> bool:
    return any(_request_header(request, name) for name in _PROXY_EVIDENCE_HEADERS)


def is_runtime_tools_request_allowed(config: RuntimeToolsConfig, request: Any) -> bool:
    if not config.loopback and not config.tokens:
        return False
    if config.loopback:
        try:
            host = str(getattr(getattr(request, "client", None), "host", "") or "").strip()
        except Exception:
            host = ""
        if (
            _is_loopback_hostname(host)
            and _host_header_is_loopback(request)
            and not _request_has_proxy_evidence(request)
        ):
            return True
    if config.tokens:
        try:
            auth = str(getattr(request, "headers", {}).get("authorization", "") or "")
        except Exception:
            auth = ""
        token = ""
        if auth.lower().startswith("bearer "):
            token = auth[7:].strip()
        if token:
            return any(hmac.compare_digest(token, allowed) for allowed in config.tokens)
    return False


__all__ = [
    "DEFAULT_RUNTIME_TOOL_PROFILES",
    "ResolvedRuntimeMode",
    "RuntimeModeInput",
    "RuntimeToolsConfig",
    "detect_runtime_mode",
    "is_runtime_tools_request_allowed",
    "normalize_runtime_mode",
    "normalize_runtime_tools",
]
