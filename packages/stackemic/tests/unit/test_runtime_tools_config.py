from __future__ import annotations

import inspect
from dataclasses import dataclass

import pytest
from stackemic.adapters.sdk import (
    RuntimeToolsConfig,
    detect_runtime_mode,
    is_runtime_tools_request_allowed,
    normalize_runtime_mode,
    normalize_runtime_tools,
)
from stackemic.runtime.boot.config.options import resolve_debug_errors


def test_auto_mode_defaults_to_prod_without_environment() -> None:
    assert detect_runtime_mode({}) == "prod"
    assert normalize_runtime_mode("auto", environ={}) == "prod"


@pytest.mark.parametrize("key", ["CI", "GITHUB_ACTIONS", "PYTEST_CURRENT_TEST"])
def test_auto_mode_resolves_to_prod_for_ci_or_pytest(key: str) -> None:
    assert detect_runtime_mode({key: "1", "STACKEMIC_MODE": "dev"}) == "prod"


def test_auto_mode_uses_environment_precedence() -> None:
    assert detect_runtime_mode({"STACKEMIC_MODE": "local", "STACKEMIC_ENV": "prod"}) == "dev"
    assert detect_runtime_mode({"STACKEMIC_ENV": "development", "APP_ENV": "prod"}) == "dev"
    assert detect_runtime_mode({"APP_ENV": "staging", "ENV": "dev"}) == "prod"
    assert detect_runtime_mode({"ENV": "production"}) == "prod"


def test_auto_mode_rejects_unknown_environment_values() -> None:
    with pytest.raises(
        ValueError, match="Unknown runtime environment value for STACKEMIC_MODE: qa"
    ):
        detect_runtime_mode({"STACKEMIC_MODE": "qa"})


@pytest.mark.parametrize(
    ("value", "mode", "expected"),
    [
        (None, "dev", RuntimeToolsConfig(health=True, devtools=True, loopback=True)),
        ("auto", "prod", RuntimeToolsConfig()),
        ("dev", "prod", RuntimeToolsConfig(health=True, devtools=True, loopback=True)),
        ("prod", "dev", RuntimeToolsConfig()),
    ],
)
def test_runtime_tools_builtin_profiles(value, mode, expected: RuntimeToolsConfig) -> None:
    assert normalize_runtime_tools(value, mode=mode) == expected


def test_runtime_tools_nested_branch_overlay() -> None:
    config = normalize_runtime_tools(
        {
            "dev": {"devtools": False, "tokens": ["alpha", "beta"]},
            "prod": {"health": True, "loopback": True},
        },
        mode="dev",
    )
    assert config == RuntimeToolsConfig(
        health=True,
        devtools=False,
        loopback=True,
        tokens=("alpha", "beta"),
    )


def test_runtime_tools_missing_active_branch_uses_builtin_profile() -> None:
    assert normalize_runtime_tools({"prod": {"health": True}}, mode="dev") == RuntimeToolsConfig(
        health=True,
        devtools=True,
        loopback=True,
    )


@pytest.mark.parametrize(
    "key",
    [
        "unknown",
        "enabled",
        "expose_" + "health",
        "expose_" + "devtools",
        "allow_" + "loopback",
        "bearer_" + "tokens",
    ],
)
def test_runtime_tools_rejects_unknown_and_legacy_branch_keys(key: str) -> None:
    with pytest.raises(TypeError, match="runtime_tools.dev only accepts"):
        normalize_runtime_tools({"dev": {key: True}}, mode="dev")


@pytest.mark.parametrize("key", ["devtools", "health", "loopback"])
def test_runtime_tools_rejects_non_bool_flags(key: str) -> None:
    with pytest.raises(TypeError, match=f"runtime_tools.dev.{key} must be a bool"):
        normalize_runtime_tools({"dev": {key: "yes"}}, mode="dev")


def test_runtime_tools_normalizes_tokens_to_tuple() -> None:
    assert normalize_runtime_tools({"prod": {"tokens": ["one"]}}, mode="prod").tokens == ("one",)


@pytest.mark.parametrize("tokens", ["one", ["valid", ""], [object()]])
def test_runtime_tools_rejects_invalid_tokens(tokens) -> None:
    with pytest.raises(TypeError, match="tokens must be an iterable of non-empty strings"):
        normalize_runtime_tools({"dev": {"tokens": tokens}}, mode="dev")


def test_runtime_tools_rejects_invalid_mode_and_runtime_tools_values() -> None:
    with pytest.raises(ValueError, match="mode must be one of: auto, dev, prod"):
        normalize_runtime_mode("staging")
    with pytest.raises(ValueError, match="runtime_tools must be one of: auto, dev, prod"):
        normalize_runtime_tools("staging", mode="dev")
    with pytest.raises(TypeError, match="runtime_tools must be a string, mapping, or None"):
        normalize_runtime_tools(1, mode="dev")
    with pytest.raises(TypeError, match="runtime_tools only accepts dev/prod branches"):
        normalize_runtime_tools({"test": {}}, mode="dev")


@dataclass
class _Client:
    host: str


class _Request:
    def __init__(
        self,
        *,
        host: str,
        authorization: str = "",
        headers: dict[str, str] | None = None,
    ) -> None:
        self.client = _Client(host)
        self.headers = {"authorization": authorization, **(headers or {})}


def test_runtime_tools_request_guard_allows_loopback_and_matching_bearer_token() -> None:
    config = RuntimeToolsConfig(loopback=True, tokens=("secret",))
    assert is_runtime_tools_request_allowed(config, _Request(host="127.0.0.1"))
    assert is_runtime_tools_request_allowed(
        RuntimeToolsConfig(tokens=("secret",)),
        _Request(host="203.0.113.10", authorization="Bearer secret"),
    )


def test_runtime_tools_request_guard_rejects_non_loopback_without_token() -> None:
    assert not is_runtime_tools_request_allowed(
        RuntimeToolsConfig(loopback=True, tokens=("secret",)),
        _Request(host="203.0.113.10"),
    )
    assert not is_runtime_tools_request_allowed(RuntimeToolsConfig(), _Request(host="127.0.0.1"))


@pytest.mark.parametrize(
    "headers",
    [
        {"forwarded": "for=203.0.113.10"},
        {"via": "1.1 reverse-proxy"},
        {"x-client-ip": "203.0.113.10"},
        {"x-forwarded-for": "203.0.113.10"},
        {"x-real-ip": "203.0.113.10"},
        {"host": "public.example"},
    ],
)
def test_runtime_tools_loopback_guard_rejects_reverse_proxy_requests(
    headers: dict[str, str],
) -> None:
    request = _Request(host="127.0.0.1", headers=headers)

    assert not is_runtime_tools_request_allowed(
        RuntimeToolsConfig(loopback=True),
        request,
    )


def test_runtime_tools_proxy_request_can_still_use_configured_token() -> None:
    request = _Request(
        host="127.0.0.1",
        authorization="Bearer secret",
        headers={
            "host": "public.example",
            "x-forwarded-for": "203.0.113.10",
        },
    )

    assert is_runtime_tools_request_allowed(
        RuntimeToolsConfig(loopback=True, tokens=("secret",)),
        request,
    )


def test_dev_runtime_tools_never_enable_tracebacks_in_prod() -> None:
    assert resolve_debug_errors(None, mode="prod") is False
    assert resolve_debug_errors(None, mode="dev") is True
    assert "runtime_tools" not in inspect.signature(resolve_debug_errors).parameters
