from __future__ import annotations

from types import SimpleNamespace

import pytest
import stackemic.adapters.sdk.registry as registry_module
from stackemic.adapters.sdk import Adapter, AdapterBuildResult, AdapterContext
from stackemic.adapters.sdk.registry import resolve_adapter, resolve_adapter_outputs
from stackemic.packaging.distributions import DistributionCompatibilityError
from stackemic.vectors import VectorBackendBuildResult

from packages.stackemic.tests.conftest import make_test_documentation_contribution


def test_resolve_adapter_none_uses_default_adapter_entry_point(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class FakeDefaultAdapter(Adapter):
        name = "default"
        output_kind = "asgi"

        def build(self, ctx: AdapterContext) -> AdapterBuildResult:
            return AdapterBuildResult(
                target=ctx,
                documentation=make_test_documentation_contribution(
                    ctx.output_name, ctx.adapter_name
                ),
            )

    monkeypatch.setattr(
        registry_module,
        "_iter_default_adapter_entry_points",
        lambda: (SimpleNamespace(name="default", load=lambda: FakeDefaultAdapter),),
    )

    adapter = resolve_adapter(None)

    assert isinstance(adapter, FakeDefaultAdapter)
    assert adapter.name == "default"


def test_resolve_adapter_entry_point_instantiates_adapter(monkeypatch: pytest.MonkeyPatch) -> None:
    class FakeAdapter(Adapter):
        name = "fake"
        output_kind = "asgi"

        def build(self, ctx: AdapterContext) -> AdapterBuildResult:
            return AdapterBuildResult(
                target=ctx,
                documentation=make_test_documentation_contribution(
                    ctx.output_name, ctx.adapter_name
                ),
            )

    monkeypatch.setattr(
        registry_module,
        "_iter_adapter_entry_points",
        lambda: (SimpleNamespace(name="fake", load=lambda: FakeAdapter),),
    )

    adapter = resolve_adapter("fake")

    assert isinstance(adapter, FakeAdapter)
    assert adapter.name == "fake"


def test_resolve_adapter_rejects_incompatible_distribution_before_load(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    loaded = False

    def load():
        nonlocal loaded
        loaded = True
        raise AssertionError("entry point must not load")

    entry_point = SimpleNamespace(
        name="fastapi",
        dist=SimpleNamespace(
            metadata={"Name": "stackemic-fastapi"},
            version="0.1.0",
        ),
        load=load,
    )
    monkeypatch.setattr(
        registry_module,
        "_iter_adapter_entry_points",
        lambda: (entry_point,),
    )

    with pytest.raises(DistributionCompatibilityError, match="stackemic-fastapi"):
        resolve_adapter("fastapi")

    assert loaded is False


def test_resolve_adapter_rejects_duplicate_named_entry_points(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    entry_points = (
        SimpleNamespace(name="fake"),
        SimpleNamespace(name="fake"),
    )
    monkeypatch.setattr(
        registry_module,
        "_iter_adapter_entry_points",
        lambda: entry_points,
    )

    with pytest.raises(ImportError, match="Multiple adapters are registered as 'fake'"):
        resolve_adapter("fake")


def test_resolve_adapter_unknown_string_fails_closed() -> None:
    with pytest.raises(ImportError):
        resolve_adapter("missing-adapter")


def test_default_entry_point_enumeration_error_names_group(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def fail(*, group: str):
        raise RuntimeError(f"metadata unavailable for {group}")

    monkeypatch.setattr(registry_module.metadata, "entry_points", fail)

    with pytest.raises(RuntimeError, match=r"stackemic\.default_adapters"):
        registry_module._iter_default_adapter_entry_points()


def test_runtime_adapter_entry_point_load_error_names_group(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def fail_load():
        raise RuntimeError("adapter module unavailable")

    monkeypatch.setattr(
        registry_module,
        "_iter_adapter_entry_points",
        lambda: (SimpleNamespace(name="broken", load=fail_load),),
    )

    with pytest.raises(ImportError, match=r"broken.*stackemic\.adapters"):
        resolve_adapter("broken")


def test_resolve_adapter_rejects_structural_shape() -> None:
    class LegacyAdapter:
        def build_app(self, config, **kwargs):
            return None

        def build_routes(self, config, **kwargs):
            return []

    with pytest.raises(TypeError, match="SDK Adapter base class"):
        resolve_adapter(LegacyAdapter())


def test_resolve_adapter_rejects_vector_backend_provider_as_output() -> None:
    class FakeVectorBackendProvider:
        name = "vectors"

        def build_vector_backend(self, *, files):
            return object()

        def vector_backend_config(self):
            return {}

        async def check_vector_readiness(self, app):
            return True

    with pytest.raises(TypeError, match="Vector backends are not transport adapters"):
        resolve_adapter(FakeVectorBackendProvider())


def test_resolve_adapter_outputs_rejects_vector_backend() -> None:
    class FakeVectorBackendProvider:
        name = "vectors"

        def build_vector_backend(self, *, files):
            return VectorBackendBuildResult(backend=object())

        def vector_backend_config(self):
            return {"uri": "memory://"}

        async def check_vector_readiness(self, app):
            return True

    with pytest.raises(TypeError, match=r"Stackemic\(\.\.\., vectors="):
        resolve_adapter_outputs([FakeVectorBackendProvider()])
