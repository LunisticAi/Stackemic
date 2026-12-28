"""Generated clients keep two classes of one name apart, or refuse to generate."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from stackemic import GET, BaseModel, Stack, Stackemic, sync
from stackemic.runtime.codegen.artifacts.client_generation.export.errors import (
    ExportMetadataError,
)
from stackemic.runtime.codegen.artifacts.client_generation.export.stacks import (
    augment_stacks_with_orphan_endpoints,
)
from stackemic.tooling.testing.helpers import testing_database_for


def _root_stack(method: str) -> type:
    def handler(self) -> dict[str, bool]:
        return {"root": True}

    handler.__name__ = method
    return type(
        "Workspace",
        (Stack(BaseModel),),
        {
            "__module__": "same_name_root",
            "__tablename__": f"same_name_root_{method}",
            method: GET(method, auth=False)(handler),
        },
    )


class SameNameClientWorkspace(BaseModel):
    __tablename__ = "same_name_child_workspaces"
    title: str = ""


def _attach(self) -> dict[str, bool]:
    return {"child": True}


_attach.__name__ = "attach"
CHILD_STACK = type(
    "Workspace",
    (Stack(SameNameClientWorkspace),),
    {"__module__": "same_name_child", "attach": GET("attach", auth=False)(_attach)},
)
ROOT_STACKS = {method: _root_stack(method) for method in ("hello", "attach")}


def _artifacts(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, method: str, prefix: str) -> Any:
    monkeypatch.setenv("STACKEMIC_CACHE_DIR", str(tmp_path / "cache"))
    root_stack = ROOT_STACKS[method]
    child = Stackemic(
        "same-name-child",
        stacks=[CHILD_STACK],
        database=testing_database_for([CHILD_STACK]),
    )
    root = Stackemic(
        "same-name-root",
        stacks=[root_stack],
        prefix=prefix,
        apps=[child],
        apps_modes={"same-name-child": "merge"},
        database=testing_database_for([root_stack, CHILD_STACK]),
        policy_defaults={"auth": {"enabled": False, "required": False}},
    )
    written = sync(root)
    path = next(
        Path(value) for value in written.values() if str(value).endswith("stackemic.artifacts.json")
    )
    return json.loads(path.read_text(encoding="utf-8"))


@pytest.mark.parametrize("prefix", ["", "/api"], ids=["no-prefix", "prefix"])
def test_each_class_keeps_its_own_endpoints(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, prefix: str
) -> None:
    artifacts = _artifacts(tmp_path, monkeypatch, "hello", prefix)

    methods = {key: set(stack["methods"]) for key, stack in artifacts["stacks"].items()}
    assert methods == {
        "same_name_root:Workspace": {"hello"},
        "same_name_child:Workspace": {"attach"},
    }
    assert set(artifacts["exports"].values()) == set(methods)


@pytest.mark.parametrize("prefix", ["", "/api"], ids=["no-prefix", "prefix"])
def test_one_endpoint_id_for_two_routes_fails_generation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, prefix: str
) -> None:
    with pytest.raises(RuntimeError, match="Workspace_attach"):
        _artifacts(tmp_path, monkeypatch, "attach", prefix)


def test_orphan_endpoint_of_an_ambiguous_name_fails_generation() -> None:
    catalog = {
        "first:Workspace": {"name": "Workspace", "module": "first"},
        "second:Workspace": {"name": "Workspace", "module": "second"},
    }
    registry = {"Workspace_attach": {"method": "GET", "path": "/attach"}}

    with pytest.raises(ExportMetadataError, match="Workspace_attach"):
        augment_stacks_with_orphan_endpoints(registry, {}, {}, catalog)
