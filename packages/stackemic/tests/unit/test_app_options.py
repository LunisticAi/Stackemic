"""``App`` holds the options that a host gives to one application, and checks each of them."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from stackemic import GET, App, BaseModel, Stack, Stackemic, sync
from stackemic.plugins.sdk import discover_plugin_providers
from stackemic.runtime.services.schema_management.target import process_databases
from stackemic.tooling.testing import testing_database_for
from starlette.testclient import TestClient

PUBLIC = {"auth": {"enabled": False, "required": False}}


class HostList(BaseModel):
    __route__ = "/workspaces"

    @GET("/")
    def read(self) -> dict[str, Any]:
        """Read the workspaces of the host."""
        return {"from": "host"}


class FirstList(BaseModel):
    __route__ = "/workspaces"

    @GET("/")
    def read(self) -> dict[str, Any]:
        """Read the workspaces and the context of the first application."""
        return {"from": "first", "ctx": self.ctx.get("label")}


class SecondList(BaseModel):
    __route__ = "/workspaces"

    @GET("/")
    def read(self) -> dict[str, Any]:
        """Read the workspaces of the second application."""
        return {"from": "second", "ctx": self.ctx.get("label")}


def _app(name: str, *models: type, **options: Any) -> Stackemic:
    options.setdefault("database", testing_database_for([HostList, FirstList, SecondList]))
    return Stackemic(
        name, stacks=[Stack(model) for model in models], policy_defaults=PUBLIC, **options
    )


class SecondNamed(BaseModel):
    @GET("/all")
    def every(self) -> dict[str, Any]:
        """Read every name of the host."""
        return {}


class NamedList(BaseModel):
    @GET("/all")
    def every(self) -> dict[str, Any]:
        """Read every name."""
        return {}


def _installed_plugins() -> list[Any]:
    """Two scopes of one merged application cannot hold the same default plugin."""
    return [
        provider.factory
        for provider in discover_plugin_providers()
        if not getattr(provider.factory, "__stackemic_provider_requires_configuration__", False)
    ]


def _paths(app: Stackemic) -> set[str]:
    return {route.path.rstrip("/") for route in app.config.routes}


# ------------------------------------------------------------------------------------- validation


@pytest.mark.parametrize(
    "path",
    [
        "",
        "billing",
        "//billing",
        "/billing//v1",
        "/billing//",
        "/..",
        "/billing/../admin",
        "/./billing",
        "/.hidden",
        "/_stackemic",
        "/_stackemic/runtime",
        "/{tenant}",
        "/billing/{tenant}",
        "/bill ing",
        "/billing\n",
        "/billing\t",
        "/billing?x=1",
        "/billing#top",
        "/%2e%2e",
        "/billing\\admin",
        "/bílling",
        "https://example.test/billing",
    ],
)
def test_an_unsafe_path_is_refused(path: str) -> None:
    with pytest.raises(ValueError, match="'first': path must start with '/'"):
        App(_app("first", FirstList), path=path)


def test_a_path_is_normalized() -> None:
    first = _app("first", FirstList)
    assert App(first).path is None
    assert App(first, path="/billing/").path == "/billing"
    assert App(first, path="/billing/v1.2_a~b-c").path == "/billing/v1.2_a~b-c"


@pytest.mark.parametrize(
    ("options", "error", "message"),
    [
        ({"path": 3}, TypeError, "path must be a string, got int"),
        ({"path": Path("/billing")}, TypeError, "path must be a string"),
        ({"path": "/", "mode": "preserve"}, ValueError, "path '/' needs merge mode"),
        ({"prefix": None}, TypeError, "prefix must be a string"),
        ({"mode": "mount"}, ValueError, "mode must be 'merge' or 'preserve'"),
        ({"mode": ["merge"]}, ValueError, "mode must be 'merge' or 'preserve'"),
        ({"mcp": "agent"}, TypeError, "mcp must be True, False, or a mapping"),
        ({"mcp": None}, TypeError, "mcp must be True, False, or a mapping"),
        ({"mcp": {"agent": "../x"}}, ValueError, "got '../x'"),
        ({"mcp": {"agent": ".."}}, ValueError, "got '..'"),
        ({"mcp": {"agent": True}}, ValueError, "got True"),
        ({"mcp": {"agent": ""}}, ValueError, "got ''"),
        ({"mcp": {"a": "same", "b": "same"}}, ValueError, "'same' to two servers"),
        ({"mcp": False, "mode": "preserve"}, ValueError, "mcp needs merge mode"),
        ({"mcp": {"a": "b"}, "mode": "preserve"}, ValueError, "mcp needs merge mode"),
    ],
)
def test_a_wrong_option_is_refused(
    options: dict[str, Any], error: type[Exception], message: str
) -> None:
    with pytest.raises(error, match=message.replace("(", r"\(")):
        App(_app("first", FirstList), **options)


def test_app_wraps_one_built_application() -> None:
    first = App(_app("first", FirstList))
    for value in (first, Stackemic, object(), None, "first"):
        with pytest.raises(TypeError, match="expects a built Stackemic application"):
            App(value)


@pytest.mark.parametrize(
    "wrap", [lambda app: app, lambda app: App(app), lambda app: {"first": app}]
)
def test_apps_takes_a_list(wrap: Any) -> None:
    with pytest.raises(TypeError, match="apps= expects a list of applications"):
        _app("host", HostList, apps=wrap(_app("first", FirstList)))


def test_the_retired_options_are_refused() -> None:
    for option in ("apps_modes", "apps_prefixes"):
        with pytest.raises(TypeError, match=option):
            _app("host", HostList, apps=[_app("first", FirstList)], **{option: {"first": "merge"}})


# ------------------------------------------------------------------------------------ subclasses


class Workspaces(App):
    """A library application: it owns its arguments and passes the options of the host."""

    def __init__(self, label: str = "library", **options: Any) -> None:
        super().__init__(_app("first", FirstList, ctx={"label": label}), **options)
        self.host: Any = None

    def on_attach(self, host: Any) -> None:
        # The host is complete: its graph, its outputs and its applications exist.
        assert host.app is not None and host.apps["first"].source is self.application
        self.host = host


def test_a_library_subclass_builds_its_application_and_attaches_to_the_host() -> None:
    library = Workspaces("shelf", path="/shelf")
    host = _app("host", HostList, apps=[library], prefix="/api")

    assert library.host is host
    assert _paths(host) == {"/api/workspaces", "/api/shelf/workspaces"}
    with TestClient(host.app) as client:
        assert client.get("/api/shelf/workspaces/").json() == {"from": "first", "ctx": "shelf"}


def test_apps_accepts_the_class_of_a_library_that_needs_no_argument() -> None:
    assert _paths(_app("host", HostList, apps=[Workspaces])) == {
        "/workspaces",
        "/apps/first/workspaces",
    }


def test_a_subclass_that_skips_the_constructor_is_refused() -> None:
    class Broken(App):
        def __init__(self) -> None:
            self.application = _app("first", FirstList)

    with pytest.raises(TypeError, match="Broken does not call super"):
        _app("host", HostList, apps=[Broken()])


def test_a_value_assigned_after_the_constructor_is_checked() -> None:
    library = App(_app("first", FirstList))
    library.path = "/../admin"
    with pytest.raises(ValueError, match="path must start with '/'"):
        _app("host", HostList, apps=[library])


# ------------------------------------------------------------------------------------------ paths


def test_merged_applications_with_one_route_start_with_the_defaults() -> None:
    host = _app(
        "host",
        HostList,
        apps=[_app("first", FirstList), _app("second", SecondList)],
        prefix="/api",
    )

    assert _paths(host) == {
        "/api/workspaces",
        "/api/apps/first/workspaces",
        "/api/apps/second/workspaces",
    }
    assert host.apps["first"].path == "/api/apps/first"
    assert host.apps["first"].mount_path is None
    with TestClient(host.app) as client:
        assert client.get("/api/workspaces/").json() == {"from": "host"}
        assert client.get("/api/apps/first/workspaces/").json()["from"] == "first"
        assert client.get("/api/apps/second/workspaces/").json()["from"] == "second"


def test_a_real_collision_names_both_applications_and_the_option() -> None:
    first, second = _app("first", FirstList), _app("second", SecondList)
    with pytest.raises(ValueError, match="Duplicate route transport: GET /workspaces") as error:
        _app("host", HostList, apps=[App(first, path="/")])
    for part in ("the root application", "application 'first'", 'App(..., path="/first")'):
        assert part in str(error.value)

    with pytest.raises(ValueError, match="Duplicate route transport") as error:
        _app("host", HostList, apps=[App(first, path="/x"), App(second, path="/x")])
    assert "'first'" in str(error.value) and "'second'" in str(error.value)


def test_nested_paths_add_up() -> None:
    leaf = _app("first", FirstList, disabled_plugins=_installed_plugins())
    middle = _app("middle", SecondList, apps=[App(leaf, path="/leaf")])
    host = _app("host", HostList, apps=[App(middle, path="/mid")], prefix="/api")

    assert _paths(host) == {
        "/api/workspaces",
        "/api/mid/workspaces",
        "/api/mid/leaf/workspaces",
    }


def test_the_path_does_not_change_the_public_names() -> None:
    host = _app("host", HostList, apps=[App(_app("first", FirstList), path="/x", prefix="Shelf")])
    assert {(route.owner, route.path.rstrip("/")) for route in host.config.routes} == {
        ("HostList", "/workspaces"),
        ("ShelfFirstList", "/x/workspaces"),
    }


def test_generated_artifacts_use_the_path(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("STACKEMIC_CACHE_DIR", str(tmp_path / "cache"))
    host = _app(
        "host",
        SecondNamed,
        apps=[App(_app("first", NamedList), path="/shelf", prefix="Shelf")],
        project_root=tmp_path,
        prefix="/api",
    )
    written = sync(host)
    for document in (written["artifacts"], str(Path(written["cache_dir"]) / "openapi.json")):
        text = Path(document).read_text(encoding="utf-8")
        assert "/shelf/shelfnamedlist/all" in text
        assert '"/shelfnamedlist/all' not in text and "/api/shelfnamedlist/all" not in text


def test_a_preserved_application_takes_a_path() -> None:
    first = _app("first", FirstList)
    host = _app("host", HostList, apps=[App(first, mode="preserve", path="/shelf")], prefix="/api")

    assert host.apps["first"].mount_path == host.apps["first"].path == "/shelf"
    assert [item.mount_path for item in process_databases(host)] == ["/shelf", None]
    with TestClient(host.app) as client:
        assert client.get("/shelf/workspaces/").json()["from"] == "first"
        assert client.get("/apps/first/workspaces/").status_code == 404


def test_preserved_paths_never_overlap() -> None:
    for first_path, second_path in (("/x", "/x"), ("/x", "/x/y"), ("/x/y", "/x")):
        with pytest.raises(ValueError, match="'first'.*'second'.*overlapping paths"):
            _app(
                "host",
                HostList,
                apps=[
                    App(_app("first", FirstList), mode="preserve", path=first_path),
                    App(_app("second", SecondList), mode="preserve", path=second_path),
                ],
            )
    # A common start of the text is not a common path.
    _app(
        "host",
        HostList,
        apps=[
            App(_app("first", FirstList), mode="preserve", path="/x"),
            App(_app("second", SecondList), mode="preserve", path="/xy"),
        ],
    )


def test_a_preserved_application_cannot_hide_a_route_of_the_host() -> None:
    with pytest.raises(ValueError, match="'/workspaces' conflicts with an existing route"):
        _app(
            "host",
            HostList,
            apps=[App(_app("first", FirstList), mode="preserve", path="/workspaces")],
        )


# --------------------------------------------------------------------------------------- context


def test_the_context_mapping_of_the_host_stays_a_mapping() -> None:
    calls: list[str] = []

    def provider(**_: Any) -> dict[str, Any]:
        calls.append("first")
        return {"label": f"request-{len(calls)}"}

    host = _app(
        "host",
        HostList,
        ctx={"service": "host-service"},
        apps=[_app("first", FirstList, ctx=provider), _app("second", SecondList)],
    )

    assert host.ctx["service"] == "host-service"
    assert calls == []
    with TestClient(host.app) as client:
        first = [client.get("/apps/first/workspaces/").json()["ctx"] for _ in range(2)]
        assert client.get("/apps/second/workspaces/").json()["ctx"] is None
    assert len(set(first)) == 2 and all(value.startswith("request-") for value in first)


def test_a_nested_context_provider_runs_for_each_request() -> None:
    leaf = _app(
        "first",
        FirstList,
        ctx=lambda **_: {"label": "leaf"},
        disabled_plugins=_installed_plugins(),
    )
    middle = _app("middle", SecondList, ctx={"label": "middle"}, apps=[leaf])
    host = _app("host", HostList, ctx={"label": "host"}, apps=[middle])

    assert host.ctx["label"] == "host"
    with TestClient(host.app) as client:
        assert client.get("/apps/middle/workspaces/").json()["ctx"] == "middle"


def test_a_provider_that_returns_another_value_fails_with_the_application_name() -> None:
    host = _app("host", HostList, apps=[_app("first", FirstList, ctx=lambda **_: 3)])
    with TestClient(host.app, raise_server_exceptions=False) as client:
        assert client.get("/apps/first/workspaces/").status_code == 500
