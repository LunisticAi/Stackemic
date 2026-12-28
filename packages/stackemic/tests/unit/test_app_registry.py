from __future__ import annotations

import re
from types import SimpleNamespace

import pytest
from stackemic.adapters.sdk import (
    AdapterLauncher,
    AdapterOutput,
    register_adapter_application,
)
from stackemic.runtime.application_service import app_registry

from packages.stackemic.tests.conftest import make_test_documentation_contribution

CANONICAL_APPLICATION_EXPORT_VALUE = (
    "stackemic.runtime.application_service.file_exports:application"
)
CANONICAL_ADAPTER_APPLICATION_EXPORT_VALUE = (
    "stackemic.runtime.application_service.file_exports:adapter_application"
)


def test_resolve_app_requires_canonical_file_export_value(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    entry_loads: list[str] = []

    def _entry_load() -> object:
        entry_loads.append("loaded")
        return object()

    resolved_app = object()

    def _file_loader(entry_point):
        assert entry_point.value == CANONICAL_APPLICATION_EXPORT_VALUE
        return resolved_app

    monkeypatch.setattr(app_registry, "load_application_export", _file_loader, raising=False)
    entry_point = SimpleNamespace(
        name="myapp",
        value=CANONICAL_APPLICATION_EXPORT_VALUE,
        load=_entry_load,
    )
    monkeypatch.setattr(app_registry, "_iter_app_entry_points", lambda: (entry_point,))

    assert app_registry.resolve_app("myapp") is resolved_app
    assert entry_loads == []


@pytest.mark.parametrize(
    "legacy_value",
    ("app:api", "module:create_app", "myapp.app:create_app", "myapp.domains.app:api"),
)
def test_resolve_app_rejects_direct_module_export_before_import(
    monkeypatch: pytest.MonkeyPatch,
    legacy_value: str,
) -> None:
    loads: list[str] = []
    entry_point = SimpleNamespace(
        name="myapp",
        value=legacy_value,
        load=lambda: loads.append("loaded"),
    )
    monkeypatch.setattr(app_registry, "_iter_app_entry_points", lambda: (entry_point,))

    with pytest.raises(LookupError, match=re.escape(CANONICAL_APPLICATION_EXPORT_VALUE)):
        app_registry.resolve_app("myapp")

    assert loads == []


def test_resolve_app_missing_name_raises_lookuperror(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        app_registry,
        "_iter_app_entry_points",
        lambda: (SimpleNamespace(name="other", load=lambda: object(), value="other:app"),),
    )

    with pytest.raises(LookupError, match="'nonexistent' not found"):
        app_registry.resolve_app("nonexistent")


def test_resolve_app_missing_name_no_apps_installed(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        app_registry,
        "_iter_app_entry_points",
        lambda: (x for x in ()),
    )

    with pytest.raises(LookupError, match="No stackemic.apps entry points are installed"):
        app_registry.resolve_app("anything")


def test_resolve_app_skips_unmatched_name(monkeypatch: pytest.MonkeyPatch) -> None:
    app_obj = object()

    def _file_loader(entry_point):
        assert entry_point.name == "beta"
        return app_obj

    monkeypatch.setattr(app_registry, "load_application_export", _file_loader, raising=False)
    monkeypatch.setattr(
        app_registry,
        "_iter_app_entry_points",
        lambda: (
            SimpleNamespace(name="alpha", load=lambda: None, value="alpha:app"),
            SimpleNamespace(
                name="beta",
                load=lambda: app_obj,
                value=CANONICAL_APPLICATION_EXPORT_VALUE,
            ),
        ),
    )

    result = app_registry.resolve_app("beta")
    assert result is app_obj


def test_list_apps_returns_all_names_and_values(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        app_registry,
        "_iter_app_entry_points",
        lambda: (
            SimpleNamespace(name="web", value="web_app:app"),
            SimpleNamespace(name="admin", value="admin_app:app"),
        ),
    )

    result = app_registry.list_apps()
    assert result == {"web": "web_app:app", "admin": "admin_app:app"}


def test_list_apps_empty_when_no_entry_points(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        app_registry,
        "_iter_app_entry_points",
        lambda: (x for x in ()),
    )

    assert app_registry.list_apps() == {}


def _adapter_owner(name: str = "tracker") -> SimpleNamespace:
    return SimpleNamespace(
        name=name,
        outputs={
            "cli": AdapterOutput(
                documentation=make_test_documentation_contribution("cli", "cli"),
                name="cli",
                adapter_name="cli",
                kind="server",
                target=object(),
                context=object(),
                is_primary=False,
            )
        },
        runtime_state=SimpleNamespace(lifespan_active=False),
    )


@pytest.mark.parametrize(
    ("entry_point_name", "legacy_value"),
    (("7-tracker.cli", "cli:cli"), ("7-tracker.mcp", "mcp_server:mcp")),
)
def test_load_adapter_applications_requires_canonical_file_export_value(
    monkeypatch: pytest.MonkeyPatch,
    entry_point_name: str,
    legacy_value: str,
) -> None:
    owner = _adapter_owner()
    loads: list[str] = []
    entry_point = SimpleNamespace(
        name=entry_point_name,
        value=legacy_value,
        load=lambda: loads.append("loaded"),
    )
    monkeypatch.setattr(
        app_registry,
        "_iter_adapter_application_entry_points",
        lambda: (entry_point,),
    )

    with pytest.raises(
        LookupError,
        match=re.escape(CANONICAL_ADAPTER_APPLICATION_EXPORT_VALUE),
    ):
        app_registry.load_adapter_applications("tracker", owner)

    assert loads == []


def test_adapter_export_suffix_names_python_attribute_not_surface(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    owner = _adapter_owner()
    target = object()
    application = register_adapter_application(
        owner=owner,
        output_name="cli",
        adapter_name="cli",
        interface_name="cli",
        surface_name="tracker",
        target=target,
        launcher=AdapterLauncher(kind="typer"),
    )
    loader_calls: list[object] = []

    def _file_loader(entry_point, resolved_owner):
        assert entry_point.name == "7-tracker.cli.cli_app"
        loader_calls.append(resolved_owner)
        return target

    monkeypatch.setattr(
        app_registry,
        "load_adapter_application_export",
        _file_loader,
        raising=False,
    )
    entry_point = SimpleNamespace(
        name="7-tracker.cli.cli_app",
        value=CANONICAL_ADAPTER_APPLICATION_EXPORT_VALUE,
        load=lambda: (_ for _ in ()).throw(
            AssertionError("adapter export entry point must not be imported directly")
        ),
    )
    monkeypatch.setattr(
        app_registry,
        "_iter_adapter_application_entry_points",
        lambda: (entry_point,),
    )

    assert app_registry.load_adapter_applications("tracker", owner) == (application,)
    assert application.target is target
    assert loader_calls == [owner]


@pytest.mark.parametrize(
    "entry_point_name",
    ("7-tracker.bad-name", "7-tracker.cli.bad export", "7-tracker..cli"),
)
def test_invalid_interface_or_export_identifier_fails_before_import(
    monkeypatch: pytest.MonkeyPatch,
    entry_point_name: str,
) -> None:
    owner = _adapter_owner()
    target = object()
    register_adapter_application(
        owner=owner,
        output_name="cli",
        adapter_name="cli",
        interface_name="cli",
        surface_name="tracker",
        target=target,
        launcher=AdapterLauncher(kind="typer"),
    )
    loads: list[str] = []
    entry_point = SimpleNamespace(
        name=entry_point_name,
        value=CANONICAL_ADAPTER_APPLICATION_EXPORT_VALUE,
        load=lambda: loads.append("loaded"),
    )
    monkeypatch.setattr(
        app_registry,
        "_iter_adapter_application_entry_points",
        lambda: (entry_point,),
    )

    with pytest.raises(ValueError, match="identifier"):
        app_registry.load_adapter_applications("tracker", owner)

    assert loads == []


def test_dotted_app_name_parses_interface_and_export_after_length_encoded_owner(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    owner = _adapter_owner("acme.tracker")
    target = object()
    application = register_adapter_application(
        owner=owner,
        output_name="cli",
        adapter_name="cli",
        interface_name="cli",
        surface_name="support",
        target=target,
        launcher=AdapterLauncher(kind="typer"),
    )

    def _file_loader(entry_point, resolved_owner):
        assert resolved_owner is owner
        return target

    monkeypatch.setattr(
        app_registry,
        "load_adapter_application_export",
        _file_loader,
        raising=False,
    )
    monkeypatch.setattr(
        app_registry,
        "_iter_adapter_application_entry_points",
        lambda: (
            SimpleNamespace(
                name="12-acme.tracker.cli.support",
                value=CANONICAL_ADAPTER_APPLICATION_EXPORT_VALUE,
                load=lambda: target,
            ),
        ),
    )

    assert app_registry.load_adapter_applications("acme.tracker", owner) == (application,)


def test_length_encoded_owner_does_not_load_other_dotted_app_exports(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    owner = _adapter_owner("acme")
    target = object()
    application = register_adapter_application(
        owner=owner,
        output_name="cli",
        adapter_name="cli",
        interface_name="cli",
        surface_name="acme",
        target=target,
        launcher=AdapterLauncher(kind="typer"),
    )
    child_loads: list[str] = []

    def _file_loader(entry_point, resolved_owner):
        assert resolved_owner is owner
        return target

    monkeypatch.setattr(
        app_registry,
        "load_adapter_application_export",
        _file_loader,
        raising=False,
    )
    monkeypatch.setattr(
        app_registry,
        "_iter_app_entry_points",
        lambda: (SimpleNamespace(name="acme.tracker", value="acme.tracker:app"),),
    )
    monkeypatch.setattr(
        app_registry,
        "_iter_adapter_application_entry_points",
        lambda: (
            SimpleNamespace(
                name="4-acme.cli",
                value=CANONICAL_ADAPTER_APPLICATION_EXPORT_VALUE,
                load=lambda: target,
            ),
            SimpleNamespace(
                name="12-acme.tracker.cli",
                value="acme.tracker.cli:cli",
                load=lambda: child_loads.append("acme.tracker.cli") or object(),
            ),
        ),
    )

    assert app_registry.load_adapter_applications("acme", owner) == (application,)
    assert child_loads == []


def test_length_prefixed_export_owner_disambiguates_interface_like_child_app(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    owner = _adapter_owner("acme")
    target = object()
    application = register_adapter_application(
        owner=owner,
        output_name="cli",
        adapter_name="cli",
        interface_name="cli",
        surface_name="support",
        target=target,
        launcher=AdapterLauncher(kind="typer"),
    )
    child_loads: list[str] = []

    def _file_loader(entry_point, resolved_owner):
        assert resolved_owner is owner
        return target

    monkeypatch.setattr(
        app_registry,
        "load_adapter_application_export",
        _file_loader,
        raising=False,
    )
    monkeypatch.setattr(
        app_registry,
        "_iter_adapter_application_entry_points",
        lambda: (
            SimpleNamespace(
                name="4-acme.cli.support",
                value=CANONICAL_ADAPTER_APPLICATION_EXPORT_VALUE,
                load=lambda: target,
            ),
            SimpleNamespace(
                name="8-acme.cli.cli",
                value="acme.child:cli",
                load=lambda: child_loads.append("acme.cli") or object(),
            ),
        ),
    )

    assert app_registry.load_adapter_applications("acme", owner) == (application,)
    assert child_loads == []


@pytest.mark.parametrize(
    "entry_point_name",
    ("acme.cli.support", "04-acme.cli", "5-acme.cli.support", "4-acme."),
)
def test_adapter_export_rejects_ambiguous_or_malformed_owner_encoding(
    monkeypatch: pytest.MonkeyPatch,
    entry_point_name: str,
) -> None:
    owner = _adapter_owner("acme")
    loads: list[str] = []
    monkeypatch.setattr(
        app_registry,
        "_iter_adapter_application_entry_points",
        lambda: (
            SimpleNamespace(
                name=entry_point_name,
                value="acme.cli:support",
                load=lambda: loads.append(entry_point_name),
            ),
        ),
    )

    with pytest.raises(ValueError, match="entry point.*invalid"):
        app_registry.load_adapter_applications("acme", owner)

    assert loads == []


def test_load_adapter_applications_rejects_duplicate_exports_before_import(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    owner = _adapter_owner()
    loads: list[str] = []
    monkeypatch.setattr(
        app_registry,
        "_iter_adapter_application_entry_points",
        lambda: (
            SimpleNamespace(
                name="7-tracker.cli",
                value="first:cli",
                load=lambda: loads.append("first"),
            ),
            SimpleNamespace(
                name="7-tracker.cli",
                value="second:cli",
                load=lambda: loads.append("second"),
            ),
        ),
    )

    with pytest.raises(app_registry.InstalledAppAmbiguous, match="tracker.cli"):
        app_registry.load_adapter_applications("tracker", owner)

    assert loads == []


def test_load_adapter_applications_rejects_wrong_adapter_export(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    owner = _adapter_owner()
    target = object()
    register_adapter_application(
        owner=owner,
        output_name="cli",
        adapter_name="cli",
        interface_name="cli",
        surface_name="tracker",
        target=target,
        launcher=AdapterLauncher(kind="typer"),
    )

    def _file_loader(entry_point, resolved_owner):
        return target

    monkeypatch.setattr(
        app_registry,
        "load_adapter_application_export",
        _file_loader,
        raising=False,
    )
    monkeypatch.setattr(
        app_registry,
        "_iter_adapter_application_entry_points",
        lambda: (
            SimpleNamespace(
                name="7-tracker.mcp",
                value=CANONICAL_ADAPTER_APPLICATION_EXPORT_VALUE,
                load=lambda: target,
            ),
        ),
    )

    with pytest.raises(TypeError, match="declares interface 'mcp'.*belongs to 'cli'"):
        app_registry.load_adapter_applications("tracker", owner)


def test_load_adapter_applications_rejects_unbound_export(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    owner = _adapter_owner()
    target = object()

    def _file_loader(entry_point, resolved_owner):
        return target

    monkeypatch.setattr(
        app_registry,
        "load_adapter_application_export",
        _file_loader,
        raising=False,
    )
    monkeypatch.setattr(
        app_registry,
        "_iter_adapter_application_entry_points",
        lambda: (
            SimpleNamespace(
                name="7-tracker.cli",
                value=CANONICAL_ADAPTER_APPLICATION_EXPORT_VALUE,
                load=lambda: target,
            ),
        ),
    )

    with pytest.raises(TypeError, match="is not registered to installed app 'tracker'"):
        app_registry.load_adapter_applications("tracker", owner)
