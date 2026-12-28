from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor

from stackemic.runtime.codegen.artifacts.client_generation.export.state_snapshot import (
    build_runtime_snapshot,
)


class _FakeClient:
    def get_available_methods(self):
        return {"list": object()}

    def bulk_list(self):
        return []


class _FakeFactory:
    def __init__(self) -> None:
        self._instance = type(
            "RuntimeInstance",
            (),
            {
                "_router": {"present": True},
                "table_names": {"items": "items"},
                "model_classes": {"Item": object},
                "stack_models": {"Item": object},
            },
        )()

    def __call__(self, *_models):
        return _FakeClient


def test_build_runtime_snapshot_is_read_only_under_concurrency() -> None:
    factory = _FakeFactory()
    before_router = dict(factory._instance._router)
    before_table_names = dict(factory._instance.table_names)
    before_model_classes = dict(factory._instance.model_classes)
    before_stack_models = dict(factory._instance.stack_models)

    def _read() -> tuple[object, dict[str, list[str]]]:
        client, cap_map, restore = build_runtime_snapshot(factory, [object()])
        restore()
        return client, cap_map

    with ThreadPoolExecutor(max_workers=8) as executor:
        results = list(executor.map(lambda _i: _read(), range(32)))

    assert all("list" in cap_map for _client, cap_map in results)
    assert all(cap_map["list"] == ["single"] for _client, cap_map in results)

    assert factory._instance._router == before_router
    assert factory._instance.table_names == before_table_names
    assert factory._instance.model_classes == before_model_classes
    assert factory._instance.stack_models == before_stack_models
