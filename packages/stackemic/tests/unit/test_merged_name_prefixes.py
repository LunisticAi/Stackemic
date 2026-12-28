"""A root and a merged child can publish classes of one name with ``apps_prefixes``."""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from stackemic import GET, POST, BaseModel, Stack, Stackemic, sync
from stackemic.adapters.cli import TyperAdapter
from stackemic.adapters.cli.projection.names import command_tokens_for_route
from stackemic.adapters.fastmcp.projection import mcp_name_for_route
from stackemic.adapters.starlette import StarletteAdapter
from stackemic.core.stacks.identity import PublicNames
from stackemic.mesh.admission import JobPolicy
from stackemic.runtime.boot.app.applications import (
    ApplicationContribution,
    bind_application_registry,
)
from stackemic.runtime.devtools.topology.builder import build_runtime_topology
from stackemic.tooling.testing import testing_database_for
from stackemic.tooling.testing.helpers import LifespanTestClient
from stackemic.vectors import Key, Vector, VectorModel
from stackemic.vectors.model import find_vector_model

PUBLIC = {"auth": {"enabled": False, "required": False}}


def _root_workspaces() -> type:
    class Workspaces(Stack(BaseModel)):
        __module__ = "prefix_root"
        __qualname__ = "Workspaces"
        __tablename__ = "prefix_root_workspaces"
        title: str = ""

        @GET("ping")
        def ping(self) -> str:
            return "root"

    return Workspaces


def _child_workspaces() -> type:
    class Workspaces(Stack(BaseModel)):
        __module__ = "prefix_child"
        __qualname__ = "Workspaces"
        __tablename__ = "prefix_child_workspaces"
        seats: int = 0

        @GET("ping")
        def ping(self) -> str:
            return "child"

        @POST("announce", events=True)
        async def announce(self, text: str) -> int:
            return len(await self.events.emit({"text": text}))

    return Workspaces


def _status(module: str) -> type:
    class Status(Stack(BaseModel)):
        __module__ = module
        __qualname__ = "Status"

        @GET("ready")
        def ready(self) -> str:
            return module

    return Status


RootWorkspaces = _root_workspaces()
ChildWorkspaces = _child_workspaces()
RootStatus = _status("prefix_root")
ChildStatus = _status("prefix_child")
NestedStatus = _status("prefix_nested")


def _child(name: str = "billing", stacks: Any = None, **options: Any) -> Stackemic:
    stacks = stacks or [ChildWorkspaces, ChildStatus]
    options.setdefault("policy_defaults", PUBLIC)
    return Stackemic(
        name, stacks=stacks, database=testing_database_for([ChildWorkspaces]), **options
    )


def _root(prefixes: dict[str, str] | None = None, **options: Any) -> Stackemic:
    options.setdefault("apps", [_child()])
    options.setdefault("stacks", [RootWorkspaces, RootStatus])
    return Stackemic(
        "prefix-root",
        apps_modes={app.name: "merge" for app in options["apps"]},
        apps_prefixes=prefixes,
        database=testing_database_for([RootWorkspaces, ChildWorkspaces]),
        policy_defaults=PUBLIC,
        **options,
    )


@pytest.fixture
def merged() -> Stackemic:
    return _root({"billing": "Billing"})


def _published(app: Stackemic) -> dict[str, str]:
    return {f"{route.owner}.{route.method_name}": route.path for route in app.config.iter_routes()}


def test_the_prefix_changes_public_names_and_default_routes(merged: Stackemic) -> None:
    assert _published(merged) == {
        "Workspaces.ping": "/prefix_root_workspaces/ping",
        "Status.ready": "/status/ready",
        "BillingWorkspaces.ping": "/prefix_child_workspaces/ping",
        "BillingWorkspaces.announce": "/prefix_child_workspaces/announce",
        "BillingStatus.ready": "/billingstatus/ready",
    }
    assert {spec.name for spec in merged.config.stacks.values()} == {
        "Workspaces",
        "Status",
        "BillingWorkspaces",
        "BillingStatus",
    }
    assert {spec.name: spec.tablename for spec in merged.config.models.values()} == {
        "Workspaces": "prefix_root_workspaces",
        "BillingWorkspaces": "prefix_child_workspaces",
        "BaseModel": None,
    }
    route = next(
        item for item in merged.config.routes if item.owner_qualified_name == "prefix_child.Status"
    )
    assert mcp_name_for_route(route) == "billingstatus_ready"
    assert command_tokens_for_route(route) == ("billingstatus", "ready")


def test_the_child_alone_and_a_root_without_prefixes_keep_their_names() -> None:
    child = _child()
    _root({"billing": "Billing"}, apps=[child])

    assert set(_published(child)) == {
        "Workspaces.ping",
        "Workspaces.announce",
        "Status.ready",
    }
    plain = _root(stacks=[RootWorkspaces])
    assert "Workspaces.announce" in _published(plain)
    assert ChildStatus.get_config().routes[0].path == "/status/ready"


def test_both_stacks_serve_and_python_calls_use_the_class() -> None:
    child = _child()
    merged = _root({"billing": "Billing"}, apps=[child])
    seen: list[str] = []
    child.events.on("billing.workspaces.announce")(lambda payload: seen.append(payload["text"]))

    with LifespanTestClient(merged.app) as client:
        assert client.get("/prefix_root_workspaces/ping").json() == "root"
        assert client.get("/prefix_child_workspaces/ping").json() == "child"
        assert client.get("/status/ready").json() == "prefix_root"
        assert client.get("/billingstatus/ready").json() == "prefix_child"
        assert merged.stack(RootWorkspaces).ping() == "root"
        assert merged.apps.billing.stack(ChildWorkspaces).ping() == "child"
        assert merged.apps.billing.stack(ChildStatus).ready() == "prefix_child"
        assert merged.apps.billing.stack(ChildWorkspaces).announce(text="hello") == 1

    assert seen == ["hello"]


def test_one_class_name_without_prefixes_still_calls_the_right_class() -> None:
    merged = _root(stacks=[RootWorkspaces])

    with LifespanTestClient(merged.app):
        assert merged.stack(RootWorkspaces).ping() == "root"
        assert merged.apps.billing.stack(ChildWorkspaces).ping() == "child"


def test_generated_clients_export_both_stacks(
    merged: Stackemic, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("STACKEMIC_CACHE_DIR", str(tmp_path / "cache"))
    written = sync(merged)
    artifacts = json.loads(Path(written["artifacts"]).read_text(encoding="utf-8"))

    assert artifacts["exports"] == {
        "WorkspacesStack": "prefix_root:Workspaces",
        "StatusStack": "prefix_root:Status",
        "BillingWorkspacesStack": "prefix_child:Workspaces",
        "BillingStatusStack": "prefix_child:Status",
    }
    assert set(artifacts["stacks"]["prefix_child:Workspaces"]["methods"]) == {"ping", "announce"}
    assert set(artifacts["stacks"]["prefix_child:Status"]["methods"]) == {"ready"}
    assert set(artifacts["stacks"]["prefix_root:Status"]["methods"]) == {"ready"}
    assert "BillingWorkspaces_ping" in artifacts["endpoints"]

    openapi = json.loads((Path(written["cache_dir"]) / "openapi.json").read_text(encoding="utf-8"))
    schemas = openapi["components"]["schemas"]
    assert "seats" in schemas["BillingWorkspaces"]["properties"]
    assert schemas["BillingWorkspaces"]["title"] == "BillingWorkspaces"
    assert "seats" not in schemas["Workspaces"]["properties"]

    client = json.loads(Path(written["clients"]["prefix-root"]).read_text(encoding="utf-8"))
    assert client["exports"] == artifacts["exports"]


def test_the_topology_shows_the_public_stack_names(merged: Stackemic) -> None:
    instance = SimpleNamespace(
        config=merged.config, _stacks=merged._stacks, public_names=merged.public_names
    )
    topology = build_runtime_topology(
        instance, adapter_documents={}, additional_exposures={}, plugin_applications=()
    )

    assert {key: item["stack_name"] for key, item in topology["stacks"].items()} == {
        "prefix_root:Workspaces": "Workspaces",
        "prefix_root:Status": "Status",
        "prefix_child:Workspaces": "BillingWorkspaces",
        "prefix_child:Status": "BillingStatus",
    }


def test_prefixes_of_nested_children_add_up() -> None:
    child = SimpleNamespace(
        runtime_state=SimpleNamespace(
            composition=SimpleNamespace(stacks=(ChildStatus, NestedStatus))
        ),
        public_names=PublicNames([(ChildStatus, ""), (NestedStatus, "Ledger")]),
        _stack_job_policies={},
        _contributed_job_policy=JobPolicy(),
    )
    root = SimpleNamespace()

    def names(prefix: str) -> list[str]:
        contribution = ApplicationContribution("billing", "merge", child, None, prefix)
        stacks = (RootStatus, ChildStatus, NestedStatus)
        bind_application_registry(root, [contribution], stacks)
        return [root.public_names.name(stack) for stack in stacks]

    assert names("Billing") == ["Status", "BillingStatus", "BillingLedgerStatus"]
    assert names("") == ["Status", "Status", "LedgerStatus"]


@pytest.mark.parametrize(
    ("mode", "prefixes", "message"),
    [
        ("merge", {"other": "Other"}, "unknown applications: other"),
        ("preserve", {"billing": "Billing"}, "keeps its own names"),
        ("merge", {"billing": "billing"}, "uppercase letter"),
        ("merge", {"billing": "Billing_"}, "uppercase letter"),
        ("merge", {"billing": ""}, "uppercase letter"),
    ],
)
def test_an_invalid_prefix_is_refused(mode: str, prefixes: dict[str, str], message: str) -> None:
    with pytest.raises(ValueError, match=message):
        Stackemic(
            "prefix-root",
            stacks=[RootWorkspaces],
            apps=[_child()],
            apps_modes={"billing": mode},
            apps_prefixes=prefixes,
            database=testing_database_for([RootWorkspaces]),
        )


@pytest.mark.parametrize(
    ("stacks", "classes"),
    [
        ([RootWorkspaces], ("prefix_root.Workspaces", "prefix_child.Workspaces")),
        ([RootStatus], ("prefix_root.Status", "prefix_child.Status")),
    ],
    ids=["schema", "endpoint"],
)
def test_a_collision_names_both_classes_both_applications_and_the_option(
    stacks: list[type],
    classes: tuple[str, str],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("STACKEMIC_CACHE_DIR", str(tmp_path / "cache"))
    if stacks == [RootStatus]:
        monkeypatch.setattr(RootStatus, "__route__", "root-status", raising=False)
        RootStatus.invalidate_cache()

    with pytest.raises(RuntimeError) as error:
        sync(_root(stacks=stacks))

    message = str(error.value)
    for part in (*classes, "the root application", "application 'billing'", "apps_prefixes"):
        assert part in message


def test_two_commands_of_one_name_explain_the_option() -> None:
    with pytest.raises(ValueError, match="Duplicate CLI command workspaces ping") as error:
        _root(
            stacks=[RootWorkspaces], adapters=[StarletteAdapter(), TyperAdapter()], mode="dev"
        ).typer.application()

    assert "application 'billing'" in str(error.value)
    assert "apps_prefixes" in str(error.value)


class PrefixedDoc(VectorModel):
    __tablename__ = "prefixed_docs"
    id: Key[str]
    vector: Vector[2]


def test_a_vector_model_is_found_by_its_class_and_module() -> None:
    qualified = f"{__name__}.PrefixedDoc"

    assert find_vector_model("PrefixedDoc", qualified_name=qualified) is PrefixedDoc
    assert find_vector_model("PrefixedDoc") is PrefixedDoc
    assert find_vector_model("PrefixedDoc", qualified_name="elsewhere.PrefixedDoc") is None
    spec = next(iter(Stack(PrefixedDoc).get_config(name_prefix="Billing").models.values()))
    assert (spec.name, spec.class_name) == ("BillingPrefixedDoc", "PrefixedDoc")
