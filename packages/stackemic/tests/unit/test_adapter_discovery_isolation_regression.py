from __future__ import annotations

from typing import Any

import pytest
from stackemic.adapters.sdk import Adapter, AdapterBuildResult, registry
from stackemic.adapters.sdk.runtime_asgi import RuntimeASGIAdapter

from packages.stackemic.tests.conftest import make_test_documentation_contribution


class _ExplicitAdapter(Adapter):
    name = "explicit"

    def __init__(self, kind: str) -> None:
        self.output_kind = kind

    def build(self, ctx: Any) -> AdapterBuildResult:
        return AdapterBuildResult(
            target=object(),
            documentation=make_test_documentation_contribution(ctx.output_name, ctx.adapter_name),
        )


@pytest.mark.parametrize("kind", ["server", "mount"])
def test_explicit_non_asgi_adapters_never_probe_entry_points(monkeypatch, kind: str) -> None:
    def fail_enumeration(*args: Any, **kwargs: Any) -> Any:
        raise RuntimeError("entry-point metadata unavailable")

    monkeypatch.setattr(registry.metadata, "entry_points", fail_enumeration)
    monkeypatch.setattr(registry, "_iter_default_adapter_entry_points", fail_enumeration)
    explicit = _ExplicitAdapter(kind)

    result = registry.resolve_adapter_outputs([explicit])

    assert result.primary_adapter_name == "runtime"
    assert list(result.adapters) == ["runtime", "explicit", "clients"]
    assert isinstance(result.adapters["runtime"], RuntimeASGIAdapter)
    assert result.adapters["explicit"] is explicit
