from __future__ import annotations

from stackemic.runtime.devtools.topology import build_runtime_topology, normalizers
from stackemic.runtime.devtools.topology.builder import build_runtime_topology as _builder_func
from stackemic.runtime.devtools.topology.identity import route_endpoint_id
from stackemic.runtime.devtools.topology.normalizers import (
    build_adapter_record,
    normalize_adapter_route_exposure,
)


def test_build_runtime_topology_exported_from_package() -> None:
    assert callable(build_runtime_topology)


def test_builder_module_owns_build_runtime_topology() -> None:
    assert callable(_builder_func)
    assert build_runtime_topology is _builder_func


def test_identity_module_exports() -> None:
    assert callable(route_endpoint_id)


def test_normalizers_module_exports() -> None:
    assert callable(normalize_adapter_route_exposure)
    assert callable(build_adapter_record)
    for retired_name in (
        "normalize_adapter_devtools_field",
        "normalize_adapter_devtools_link",
        "normalize_adapter_devtools_card",
    ):
        assert not hasattr(normalizers, retired_name)
