"""Every shape of a merged application gives artifacts that each strict reader accepts."""

from __future__ import annotations

import json
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from stackemic import GET, App, BaseModel, Stack, Stackemic, sync
from stackemic.adapters.starlette import StarletteAdapter
from stackemic.runtime.codegen.artifacts.client_generation.artifacts_contract import (
    assert_strict_artifact_v3,
)
from stackemic.runtime.codegen.catalog.projects import loadArtifacts
from stackemic.schema import Mapped, String, mapped_column
from stackemic.tooling.analysis.metadata_types import (
    MetadataSource,
    metadata_snapshot_from_artifact_v3,
)
from stackemic.tooling.testing import testing_database_for


class Agent(BaseModel):
    __tablename__ = "merged_artifact_agents"
    id: Mapped[str] = mapped_column(String(32), primary_key=True)


class Turn(BaseModel):
    __tablename__ = "merged_artifact_turns"
    id: Mapped[str] = mapped_column(String(32), primary_key=True)

    @GET("active", auth=False)
    def active(self) -> int:
        return 0


class Agents(Stack(Agent, Turn)):  # type: ignore[misc]
    """A stack with another name than its model, and a companion model with an endpoint."""

    @GET("count", auth=False)
    def count(self) -> int:
        return 0


def _workspaces(module: str) -> type:
    class Workspaces(Stack(BaseModel)):  # type: ignore[misc]
        __module__ = module
        __qualname__ = "Workspaces"
        __route__ = f"{module}-workspaces"

        @GET("size", auth=False)
        def size(self) -> int:
            return 0

    return Workspaces


HostWorkspaces = _workspaces("artifact_host")
ChildWorkspaces = _workspaces("artifact_child")


def _app(name: str, *stacks: type, **options: Any) -> Stackemic:
    return Stackemic(
        name,
        stacks=list(stacks),
        adapters=[StarletteAdapter()],
        database=testing_database_for([Stack(Agent, Turn)]),
        **options,
    )


def _host(*apps: Any) -> Stackemic:
    return _app("host", HostWorkspaces, apps=list(apps), prefix="/api")


SHAPES: dict[str, Callable[[], Stackemic]] = {
    "default-path": lambda: _host(_app("child", Agents)),
    "root-path": lambda: _host(App(_app("child", Agents), path="/")),
    "own-path": lambda: _host(App(_app("child", Agents), path="/x")),
    "prefix": lambda: _host(App(_app("child", Agents, ChildWorkspaces), prefix="Child")),
    "path-and-prefix": lambda: _host(
        App(_app("child", Agents, ChildWorkspaces), path="/x", prefix="Child")
    ),
    "two-prefixes": lambda: _host(
        App(_app("first", Agents), prefix="First"),
        App(_app("second", ChildWorkspaces), prefix="Second"),
    ),
    "preserve": lambda: _host(App(_app("child", Agents, ChildWorkspaces), mode="preserve")),
}

SOURCE = MetadataSource()


@pytest.fixture(autouse=True)
def _cache(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("STACKEMIC_CACHE_DIR", str(tmp_path / "cache"))


def _read(path: str) -> dict[str, Any]:
    payload: dict[str, Any] = json.loads(Path(path).read_text(encoding="utf-8"))
    return payload


@pytest.mark.parametrize("shape", SHAPES)
def test_sync_writes_artifacts_that_every_reader_accepts(shape: str) -> None:
    api = SHAPES[shape]()
    api.clients.client("desktop", endpoints=["Workspaces.*"])

    written = sync(api)

    artifacts = _read(written["artifacts"])
    assert_strict_artifact_v3(artifacts)
    assert_strict_artifact_v3(_read(written["clients"]["desktop"]))
    assert loadArtifacts(written["cache_dir"]) == artifacts
    snapshot = metadata_snapshot_from_artifact_v3(artifacts, source=SOURCE)
    assert set(snapshot.models) == set(artifacts["models"])
    paths = {endpoint["path"] for endpoint in artifacts["endpoints"].values()}
    assert paths <= {route.path for route in api.config.iter_routes()}


def test_a_client_can_select_the_stacks_of_a_prefixed_application() -> None:
    api = SHAPES["path-and-prefix"]()
    api.clients.client("child", endpoints=["ChildWorkspaces.*", "ChildAgents.*"])

    written = sync(api)

    client = _read(written["clients"]["child"])
    assert_strict_artifact_v3(client)
    assert set(client["exports"]) >= {"ChildWorkspacesStack", "ChildAgentsStack"}
    assert "WorkspacesStack" not in client["exports"]


def test_a_prefixed_model_keeps_its_identity_and_states_its_public_name() -> None:
    artifacts = _read(sync(SHAPES["prefix"]())["artifacts"])

    model = artifacts["models"][f"{__name__}:Agent"]
    assert (model["module"], model["name"], model["public_name"]) == (
        __name__,
        "Agent",
        "ChildAgent",
    )
    assert "public_name" not in artifacts["models"]["artifact_host:Workspaces"]


def test_sync_refuses_to_write_artifacts_that_no_client_can_read(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from stackemic.runtime.codegen.artifacts.client_generation.export import write

    def refuse(_payload: Any) -> None:
        raise ValueError("Model identity contradicts key: x:Y")

    monkeypatch.setattr(write, "assert_strict_artifact_v3", refuse)

    with pytest.raises(RuntimeError, match="Model identity contradicts key"):
        sync(_app("plain", HostWorkspaces))

    assert not list(tmp_path.rglob("stackemic.artifacts.json"))
