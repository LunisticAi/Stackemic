"""Dynamic `dynamic()` imported artefact integration coverage.

This packet covers the fake workspace flow where a Factory resolves stack classes
from per-plugin modules at expansion time.
"""

# Factory source bindings such as data and plugin are injected by the Factory metaclass.
# ruff: noqa: F821

from __future__ import annotations

from pathlib import Path
from textwrap import dedent
from typing import Any

import pytest
from sqlalchemy import text
from sqlalchemy.orm import Session as SASession
from stackemic import POST, Artefact, BaseModel, Factory, Session, Stackemic, dynamic
from stackemic.core.context.endpoint import (
    EndpointContext,
    clear_current_endpoint_context,
    set_current_endpoint_context,
)
from stackemic.core.context.values import Ctx
from stackemic.core.contracts.config import RouteOptions, RouteSpec, TypeInfo
from stackemic.core.session import Session as _Session
from stackemic.databases import SQLite
from stackemic.databases.migrations import migration_connection, prepare_database
from stackemic.runtime.services.schema_management.target import migration_target
from stackemic.tooling.testing.helpers import LifespanTestClient


class _WorkspaceService:
    """Simple request-time service passed to generated `self.ctx.workspace`."""

    def __init__(self) -> None:
        self.launch_calls: list[tuple[str, str]] = []

    def launch(self, plugin_id: str, prompt: str) -> None:
        self.launch_calls.append((plugin_id, prompt))


def _render_imported_runtime(plugin_root: Path, plugin_id: str, suffix: str = "") -> None:
    plugin_root.mkdir(parents=True, exist_ok=True)
    plugin_root.joinpath("stackemic.py").write_text(
        dedent(
            f"""
            from stackemic import BaseModel, POST, Session, Stack


            class ImportedRuntime(Stack(BaseModel)):
                plugin_slug: str = {plugin_id!r}

                @POST("launch")
                def launch(self, prompt):
                    bound_session = Session.require_bound()
                    self.ctx.workspace.launch({plugin_id!r}, prompt)
                    return {{
                        "plugin_slug": {plugin_id!r},
                        "prompt": prompt,
                        "session_bound": bound_session is not None,
                        "suffix": {suffix!r},
                    }}
            """
        ).strip()
        + "\n"
    )


def _make_factory(plugin_roots: dict[str, Path]):
    defs = [
        type("Plugin", (), {"plugin_id": name, "safe_id": name, "root": str(path)})
        for name, path in plugin_roots.items()
    ]

    class WorkspacePluginFactory(Factory, hotswap=True):
        tag = "workspace.plugins"

        def load(self):
            return type("Payload", (), {"plugins": defs})

        for plugin in data.plugins:

            class Runtime(Artefact(dynamic("{plugin.root}/stackemic.py"), hotswap=True)):
                __name__ = f"Runtime_{plugin.safe_id}"
                __tablename__ = f"workspace_{plugin.safe_id}_runtime"
                plugin_id: str = plugin.plugin_id
                active: bool = True

                @POST("disable")
                def disable(self):
                    return {"plugin_id": plugin.plugin_id, "active": False}

    return WorkspacePluginFactory


def _endpoint_context(app: Any) -> EndpointContext:
    spec = RouteSpec(
        id="integration",
        owner="integration",
        path="/integration",
        http_method="POST",
        method_name="launch",
        handler=lambda: None,
        type_info=TypeInfo(),
        options=RouteOptions(),
    )
    return EndpointContext(
        app=app, request=None, route_spec=spec, _ctx=Ctx(getattr(app, "ctx", {}) or {})
    )


def _find_generated_stacks(api: Stackemic) -> list[type[BaseModel]]:
    return [stack for stack in api._stacks if stack.__name__.startswith("Runtime_")]


def test_dynamic_imported_artefacts_end_to_end_fake_workspace(tmp_path) -> None:
    plugin_roots = {
        "alpha": tmp_path / "workspace" / "alpha",
        "beta": tmp_path / "workspace" / "beta",
    }
    for plugin_id in plugin_roots:
        _render_imported_runtime(plugin_roots[plugin_id], plugin_id)

    factory = _make_factory(plugin_roots)

    workspace = _WorkspaceService()
    api = Stackemic(
        "dynamic-factory",
        stacks=[],
        factories=[factory],
        database=SQLite(str(tmp_path / "dynamic.db")),
        project_root=tmp_path,
        ctx={"workspace": workspace},
        mode="dev",
        schema_management={"mode": "bootstrap"},
    )
    with migration_connection(api.database_runtime.engine) as connection:
        prepare_database(migration_target(api), connection, app=api)

    stacks = _find_generated_stacks(api)
    assert {stack.__name__ for stack in stacks} == {"Runtime_alpha", "Runtime_beta"}

    expected_tables = {"workspace_alpha_runtime", "workspace_beta_runtime"}
    assert {stack.__tablename__ for stack in stacks} == expected_tables

    # Per-item selectors must include host and inherited fields.
    alpha = next(stack for stack in stacks if stack.__name__.endswith("alpha"))
    beta = next(stack for stack in stacks if stack.__name__.endswith("beta"))
    assert alpha.__stackemic_artefact__["selector_values"]["plugin_id"] == "alpha"
    assert beta.__stackemic_artefact__["selector_values"]["plugin_id"] == "beta"
    assert "plugin_slug" in alpha.__stackemic_artefact__["selector_values"]

    ctx = _endpoint_context(api)
    set_current_endpoint_context(ctx)
    engine = api.database_runtime.engine
    try:
        with SASession(bind=engine) as db_session:
            with _Session.use(db_session):
                launch_result = alpha.where(plugin_slug="alpha").launch(prompt="ping")
                disable_result = alpha.where(plugin_id="alpha").disable()

        assert launch_result["plugin_slug"] == "alpha"
        assert launch_result["session_bound"] is True
        assert workspace.launch_calls == [("alpha", "ping")]
        assert disable_result == {"plugin_id": "alpha", "active": False}
        with SASession(bind=engine) as db_session:
            with _Session.use(db_session):
                with pytest.raises(TypeError):
                    alpha.where(does_not_exist="x")

                beta.where(plugin_slug="beta").launch(prompt="pong")
                assert workspace.launch_calls[-1] == ("beta", "pong")
    finally:
        clear_current_endpoint_context()


def test_dynamic_hotswap_lifecycle_retire_edit_cleanup(tmp_path) -> None:
    def make_db_factory() -> tuple[Any, Path]:
        db_path = tmp_path / "dynamic-hotswap.db"
        plugin_roots = {
            "alpha": tmp_path / "workspace_edit" / "alpha",
            "beta": tmp_path / "workspace_edit" / "beta",
        }
        for plugin_id in plugin_roots:
            _render_imported_runtime(plugin_roots[plugin_id], plugin_id)
        return _make_factory(plugin_roots), db_path, plugin_roots

    factory_v1, db_path, plugin_roots = make_db_factory()

    api_v1 = Stackemic(
        "dynamic-hotswap",
        stacks=[],
        factories=[factory_v1],
        database=SQLite(str(db_path)),
        project_root=tmp_path,
        ctx={"workspace": _WorkspaceService()},
        mode="dev",
        schema_management={"mode": "bootstrap"},
    )

    with LifespanTestClient(api_v1.app):
        rows_v1 = api_v1._hotswap_registry.list()
    assert {row["table_name"] for row in rows_v1} == {
        "workspace_alpha_runtime",
        "workspace_beta_runtime",
    }
    assert all(row["source"]["kind"] == "dynamic" for row in rows_v1)

    # Remove beta and rebuild. Beta should be retired, not dropped immediately.
    factory_v2 = _make_factory({"alpha": plugin_roots["alpha"]})
    api_v2 = Stackemic(
        "dynamic-hotswap",
        stacks=[],
        factories=[factory_v2],
        database=SQLite(str(db_path)),
        project_root=tmp_path,
        ctx={"workspace": _WorkspaceService()},
        mode="dev",
        schema_management={"mode": "bootstrap"},
    )

    with LifespanTestClient(api_v2.app):
        rows_v2 = api_v2._hotswap_registry.list()
        assert len(rows_v2) == 2
        retired = [row for row in rows_v2 if row["retired_at"] is not None]
        assert {row["table_name"] for row in retired} == {"workspace_beta_runtime"}

        engine = api_v2.database_runtime.engine
        with engine.begin() as conn:
            conn.execute(
                text(
                    """
                    UPDATE _stackemic_hotswap_metadata
                    SET last_seen = datetime('2000-01-01T00:00:00Z')
                    WHERE table_name = 'workspace_beta_runtime'
                    """
                )
            )

        api_v2._hotswap_registry.cleanup_expired()
        rows_after_cleanup = api_v2._hotswap_registry.list()
        assert {row["table_name"] for row in rows_after_cleanup} == {"workspace_alpha_runtime"}
    current_session = Session.get()
    if current_session is not None:
        current_session.commit()
        current_session.close()
    Session.clear()
    api_v1.database_runtime.engine.dispose()
    api_v2.database_runtime.engine.dispose()
    engine.dispose()

    # Rebuild with edited module content for alpha: fingerprint must update without error.
    _render_imported_runtime(plugin_roots["alpha"], "alpha", suffix="reloaded")
    factory_v3 = _make_factory({"alpha": plugin_roots["alpha"]})

    api_v3 = Stackemic(
        "dynamic-hotswap",
        stacks=[],
        factories=[factory_v3],
        database=SQLite(str(db_path)),
        project_root=tmp_path,
        ctx={"workspace": _WorkspaceService()},
        mode="dev",
        schema_management={"mode": "bootstrap"},
    )

    with LifespanTestClient(api_v3.app):
        rows_v3 = api_v3._hotswap_registry.list()
    assert len(rows_v3) == 1
    alpha_rows_v2 = {
        row["table_name"]: row for row in rows_v2 if row["table_name"].startswith("workspace_alpha")
    }
    alpha_rows_v3 = {row["table_name"]: row for row in rows_v3}
    assert (
        alpha_rows_v2["workspace_alpha_runtime"]["fingerprint"]
        != alpha_rows_v3["workspace_alpha_runtime"]["fingerprint"]
    )
