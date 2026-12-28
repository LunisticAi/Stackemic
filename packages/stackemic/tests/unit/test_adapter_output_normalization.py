from __future__ import annotations

from dataclasses import dataclass
from types import SimpleNamespace

import pytest
from stackemic.adapters.sdk import Adapter, AdapterBuildResult
from stackemic.adapters.sdk.registry import ResolvedAdapterOutputs, resolve_adapter_outputs

from packages.stackemic.tests.conftest import make_test_documentation_contribution


@dataclass
class _Adapter(Adapter):
    name: str
    output_kind: str

    def build(self, ctx):
        return AdapterBuildResult(
            target=object(),
            documentation=make_test_documentation_contribution(ctx.output_name, ctx.adapter_name),
        )


def test_none_normalizes_to_default_adapter(monkeypatch):
    calls = []
    adapter = _Adapter(name="default_asgi", output_kind="asgi")

    def fake_resolve(spec):
        calls.append(spec)
        assert spec is None
        return adapter

    monkeypatch.setattr("stackemic.adapters.sdk.registry.resolve_adapter", fake_resolve)

    result = resolve_adapter_outputs(None)

    assert isinstance(result, ResolvedAdapterOutputs)
    assert calls == [None]
    assert result.primary_adapter_name == "default_asgi"
    assert list(result.adapters) == ["default_asgi", "clients"]
    assert result.adapters["default_asgi"] is adapter


def test_rejects_non_list_adapters():
    with pytest.raises(
        TypeError, match="Stackemic\\(..., adapters=\\.\\.\\.\\) must be a list of adapter specs\\."
    ):
        resolve_adapter_outputs({"http": "bad"})


def test_empty_list_is_rejected():
    with pytest.raises(ValueError, match=r"adapters=\[\]\) must not be empty"):
        resolve_adapter_outputs([])


def test_server_only_adapters_use_runtime_host():
    mcp = _Adapter(name="fastmcp", output_kind="server")

    result = resolve_adapter_outputs([mcp])

    assert result.primary_adapter_name == "runtime"
    assert list(result.adapters) == ["runtime", "fastmcp", "clients"]
    assert result.adapters["fastmcp"] is mcp


def test_uses_core_runtime_asgi_when_server_adapter_has_no_installed_default(monkeypatch):
    mcp = _Adapter(name="fastmcp", output_kind="server")
    monkeypatch.setattr(
        "stackemic.adapters.sdk.registry._iter_default_adapter_entry_points",
        lambda: (),
    )

    result = resolve_adapter_outputs([mcp])

    assert result.primary_adapter_name == "runtime"
    assert list(result.adapters) == ["runtime", "fastmcp", "clients"]


def test_uses_explicit_asgi_adapter_as_primary():
    adapter = _Adapter(name="fastapi", output_kind="asgi")

    result = resolve_adapter_outputs([adapter])

    assert result.primary_adapter_name == "fastapi"
    assert list(result.adapters) == ["fastapi", "clients"]
    assert result.adapters["fastapi"] is adapter


def test_default_adapter_must_be_asgi(monkeypatch):
    adapter = _Adapter(name="broken", output_kind="server")

    monkeypatch.setattr(
        "stackemic.adapters.sdk.registry._iter_default_adapter_entry_points",
        lambda: (SimpleNamespace(name="broken", load=lambda: adapter),),
    )

    with pytest.raises(TypeError, match="default adapter output must be ASGI-callable"):
        resolve_adapter_outputs(None)


def test_mount_only_adapters_use_runtime_host():
    adapter = _Adapter(name="swagger", output_kind="mount")

    result = resolve_adapter_outputs([adapter])
    assert result.primary_adapter_name == "runtime"
    assert result.adapters["runtime"].name == "runtime"
    assert result.adapters["swagger"] is adapter


def test_rejects_secondary_asgi_output():
    primary = _Adapter(name="starlette", output_kind="asgi")
    secondary = _Adapter(name="fastapi", output_kind="asgi")

    with pytest.raises(
        TypeError,
        match="Only one ASGI adapter is supported; pass one ASGI adapter plus non-ASGI server adapters\\.",
    ):
        resolve_adapter_outputs([primary, secondary])


def test_resolves_mixed_output_kinds():
    asgi = _Adapter(name="starlette", output_kind="asgi")
    server = _Adapter(name="fastmcp", output_kind="server")

    result = resolve_adapter_outputs([asgi, server])

    assert result.adapters["starlette"] is asgi
    assert result.adapters["fastmcp"] is server
    assert result.primary_adapter_name == "starlette"


def test_resolves_mount_output_kind_as_secondary():
    asgi = _Adapter(name="starlette", output_kind="asgi")
    swagger = _Adapter(name="swagger", output_kind="mount")

    result = resolve_adapter_outputs([swagger, asgi])

    assert result.primary_adapter_name == "starlette"
    assert result.adapters["starlette"] is asgi
    assert result.adapters["swagger"] is swagger


def test_rejects_duplicate_adapter_names():
    one = _Adapter(name="fastmcp", output_kind="server")
    two = _Adapter(name="fastmcp", output_kind="server")

    with pytest.raises(TypeError, match="Duplicate adapter name 'fastmcp'"):
        resolve_adapter_outputs([one, two])
