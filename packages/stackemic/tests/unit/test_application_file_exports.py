from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import sys
import tempfile
from pathlib import Path
from types import ModuleType, SimpleNamespace

import pytest
from stackemic.runtime.application_service import file_exports
from stackemic.runtime.application_service.file_exports import (
    ADAPTER_APPLICATION_EXPORT_VALUE,
    APPLICATION_EXPORT_VALUE,
    application_payload_key,
    load_adapter_application_export,
    load_application_export,
    parse_adapter_export_name,
)

_PRIVATE_PREFIX = file_exports.PRIVATE_NAMESPACE_PREFIX


@pytest.fixture()
def isolated_sys_modules(monkeypatch: pytest.MonkeyPatch):
    """Keep private modules and flat aliases out of the surrounding process."""

    private_names = [name for name in list(sys.modules) if name.startswith(_PRIVATE_PREFIX)]
    snapshot = {
        name: sys.modules[name] for name in (*private_names, "app", "mcp") if name in sys.modules
    }
    for name in (*private_names, "app"):
        sys.modules.pop(name, None)
    yield
    for name in (*private_names, "app"):
        sys.modules.pop(name, None)
    sys.modules.update(snapshot)


class _FakeDistribution:
    def __init__(self, root: Path, name: str, *, editable: bool = False) -> None:
        self.root = Path(root)
        self.metadata = {"Name": name}
        self.version = "1.0.0"
        self.files: tuple[str, ...] = ()
        self._editable = editable
        self._path = self.root / f"{name}-1.0.dist-info"

    def locate_file(self, relative: object) -> Path:
        return self.root / str(relative)

    def read_text(self, filename: str) -> str | None:
        if filename == "direct_url.json" and self._editable:
            return json.dumps({"dir_info": {"editable": True}, "url": self.root.as_uri()})
        return None


def _payload_key(distribution: _FakeDistribution, owner_name: str) -> str:
    return application_payload_key(str(distribution.metadata["Name"]), owner_name)


def _private_module_name(distribution: _FakeDistribution, owner_name: str, module: str) -> str:
    return f"{_PRIVATE_PREFIX}{_payload_key(distribution, owner_name)}.{module}"


def _counting_body(count: Path, extra: str = "") -> str:
    return (
        "from pathlib import Path\n"
        f"_COUNT = Path({str(count)!r})\n"
        "_COUNT.write_text(str((int(_COUNT.read_text()) if _COUNT.exists() else 0) + 1))\n"
        f"{extra}"
    )


def _write_wheel_payload(
    root: Path,
    name: str,
    owner_name: str,
    modules: dict[str, str],
) -> _FakeDistribution:
    distribution = _FakeDistribution(root, name)
    payload_directory = (
        root / file_exports.PAYLOAD_DIRECTORY / _payload_key(distribution, owner_name)
    )
    payload_directory.mkdir(parents=True)
    for module_name, body in modules.items():
        (payload_directory / f"{module_name}.py").write_text(body, encoding="utf-8")
    return distribution


def test_resolver_sentinels_are_declared() -> None:
    assert isinstance(file_exports.application, object)
    assert isinstance(file_exports.adapter_application, object)
    assert file_exports.application is not file_exports.adapter_application


def test_payload_key_is_canonical_and_stable() -> None:
    expected = hashlib.sha256(b"tracker\0tracker").hexdigest()

    assert application_payload_key("tracker", "tracker") == expected
    assert application_payload_key("Tracker", "tracker") == expected
    assert application_payload_key("tracker", "other") != expected
    assert application_payload_key("STACKEMIC-SHOP", "shop") == application_payload_key(
        "stackemic-shop", "shop"
    )


@pytest.mark.parametrize(
    ("entry_point_name", "expected"),
    (
        ("7-tracker.cli", ("tracker", "cli", None)),
        ("7-tracker.cli.cli_app", ("tracker", "cli", "cli_app")),
        ("7-tracker.mcp.support", ("tracker", "mcp", "support")),
        ("12-acme.tracker.cli", ("acme.tracker", "cli", None)),
        ("4-acme.mcp", ("acme", "mcp", None)),
    ),
)
def test_parser_accepts_canonical_names(
    entry_point_name: str,
    expected: tuple[str, str, str | None],
) -> None:
    assert parse_adapter_export_name(entry_point_name) == expected


@pytest.mark.parametrize(
    "entry_point_name",
    (
        "7-tracker.bad-name",
        "7-tracker.cli.bad export",
        "7-tracker..cli",
        "cli:cli",
        "tracker",
        "7-tracker.",
        "07-tracker.cli",
        "5-tracker.cli",
        "4-acme.",
    ),
)
def test_parser_rejects_malformed_names(entry_point_name: str) -> None:
    with pytest.raises(ValueError, match="identifier|owner length|must use"):
        parse_adapter_export_name(entry_point_name)


def test_wheel_distribution_loads_application_export_once(
    tmp_path: Path,
    isolated_sys_modules,
) -> None:
    count = tmp_path / "app-count.txt"
    distribution = _write_wheel_payload(
        tmp_path,
        "tracker",
        "tracker",
        {"app": _counting_body(count, "\napi = {'scope': 'tracker'}\n")},
    )
    entry_point = SimpleNamespace(
        name="tracker",
        value=APPLICATION_EXPORT_VALUE,
        dist=distribution,
    )

    exported = load_application_export(entry_point)

    assert exported == {"scope": "tracker"}
    assert count.read_text(encoding="utf-8") == "1"
    assert _private_module_name(distribution, "tracker", "app") in sys.modules
    assert "app" not in sys.modules

    assert load_application_export(entry_point) is exported
    assert count.read_text(encoding="utf-8") == "1"


def test_same_owner_from_different_distribution_locations_does_not_reuse_stale_module(
    tmp_path: Path,
    isolated_sys_modules,
) -> None:
    first = _write_wheel_payload(
        tmp_path / "first",
        "tracker",
        "tracker",
        {"app": "api = {'version': 'first'}\n"},
    )
    second = _write_wheel_payload(
        tmp_path / "second",
        "tracker",
        "tracker",
        {"app": "api = {'version': 'second'}\n"},
    )

    first_export = load_application_export(
        SimpleNamespace(name="tracker", value=APPLICATION_EXPORT_VALUE, dist=first)
    )
    second_export = load_application_export(
        SimpleNamespace(name="tracker", value=APPLICATION_EXPORT_VALUE, dist=second)
    )

    assert first_export == {"version": "first"}
    assert second_export == {"version": "second"}
    assert second_export is not first_export


def test_editable_distribution_loads_application_export_from_source_root(
    tmp_path: Path,
    isolated_sys_modules,
) -> None:
    count = tmp_path / "app-count.txt"
    (tmp_path / "app.py").write_text(
        _counting_body(count, "\napi = object()\n"),
        encoding="utf-8",
    )
    distribution = _FakeDistribution(tmp_path, "tracker", editable=True)
    entry_point = SimpleNamespace(
        name="tracker",
        value=APPLICATION_EXPORT_VALUE,
        dist=distribution,
    )

    assert load_application_export(entry_point) is not None
    assert count.read_text(encoding="utf-8") == "1"


@pytest.mark.skipif(os.name == "nt", reason="POSIX symlink contract")
def test_editable_source_root_link_loads_the_export_of_the_real_folder(
    tmp_path: Path,
    isolated_sys_modules,
) -> None:
    project = tmp_path / "project"
    project.mkdir()
    count = tmp_path / "app-count.txt"
    (project / "app.py").write_text(
        _counting_body(count, "\napi = object()\n"),
        encoding="utf-8",
    )
    linked_root = tmp_path / "trees" / "project"
    linked_root.parent.mkdir()
    linked_root.symlink_to(project, target_is_directory=True)
    distribution = _FakeDistribution(linked_root, "tracker", editable=True)

    assert file_exports._editable_source_root(distribution) == project.resolve()
    assert (
        load_application_export(
            SimpleNamespace(name="tracker", value=APPLICATION_EXPORT_VALUE, dist=distribution)
        )
        is not None
    )
    assert count.read_text(encoding="utf-8") == "1"


@pytest.mark.skipif(os.name == "nt", reason="POSIX symlink contract")
@pytest.mark.parametrize("target", ["missing", "file"])
def test_editable_source_root_link_to_no_folder_is_refused(
    tmp_path: Path,
    target: str,
) -> None:
    destination = tmp_path / "destination"
    if target == "file":
        destination.write_text("not a folder\n", encoding="utf-8")
    linked_root = tmp_path / "linked-project"
    linked_root.symlink_to(destination)
    distribution = _FakeDistribution(linked_root, "tracker", editable=True)

    with pytest.raises(LookupError, match="must be a directory") as raised:
        file_exports._editable_source_root(distribution)

    assert str(linked_root) in str(raised.value)


def test_adapter_export_loads_interface_file_with_temporary_app_alias(
    tmp_path: Path,
    isolated_sys_modules,
) -> None:
    app_count = tmp_path / "app-count.txt"
    cli_count = tmp_path / "cli-count.txt"
    distribution = _write_wheel_payload(
        tmp_path,
        "tracker",
        "tracker",
        {
            "app": _counting_body(app_count, "\napi = {'scope': 'tracker'}\n"),
            "cli": _counting_body(cli_count) + "\nfrom app import api\ncli = api\n",
        },
    )
    entry_point = SimpleNamespace(
        name="7-tracker.cli",
        value=ADAPTER_APPLICATION_EXPORT_VALUE,
        dist=distribution,
    )

    exported = load_adapter_application_export(entry_point, SimpleNamespace(name="tracker"))

    assert exported == {"scope": "tracker"}
    assert app_count.read_text(encoding="utf-8") == "1"
    assert cli_count.read_text(encoding="utf-8") == "1"
    assert "app" not in sys.modules

    assert load_adapter_application_export(entry_point, SimpleNamespace(name="tracker")) is exported
    assert app_count.read_text(encoding="utf-8") == "1"
    assert cli_count.read_text(encoding="utf-8") == "1"


def test_application_loads_flat_sibling_modules_without_leaking_public_aliases(
    tmp_path: Path,
    isolated_sys_modules,
) -> None:
    import mcp as sdk_mcp

    preexisting_plugins = ModuleType("plugins")
    preexisting_plugins.VALUE = "external"
    sys.modules["plugins"] = preexisting_plugins
    distribution = _write_wheel_payload(
        tmp_path,
        "tracker",
        "tracker",
        {
            "app": (
                "from plugins import VALUE as PLUGIN_VALUE\n"
                "from reporting import VALUE as REPORT_VALUE\n"
                "api = {'plugin': PLUGIN_VALUE, 'report': REPORT_VALUE}\n"
            ),
            "plugins": "from reporting import VALUE\nVALUE = 'local-' + VALUE\n",
            "reporting": "VALUE = 'report'\n",
            "mcp": "raise AssertionError('local mcp must not load as the SDK')\n",
        },
    )

    exported = load_application_export(
        SimpleNamespace(name="tracker", value=APPLICATION_EXPORT_VALUE, dist=distribution)
    )

    assert exported == {"plugin": "local-report", "report": "report"}
    assert sys.modules["plugins"] is preexisting_plugins
    assert "reporting" not in sys.modules
    assert sys.modules["mcp"] is sdk_mcp


def test_dotted_owner_uses_exact_payload_namespace(
    tmp_path: Path,
    isolated_sys_modules,
) -> None:
    count = tmp_path / "app-count.txt"
    distribution = _write_wheel_payload(
        tmp_path,
        "acme-tracker",
        "acme.tracker",
        {"app": _counting_body(count, "\napi = object()\n")},
    )

    load_application_export(
        SimpleNamespace(
            name="acme.tracker",
            value=APPLICATION_EXPORT_VALUE,
            dist=distribution,
        )
    )

    assert application_payload_key("acme-tracker", "tracker") != _payload_key(
        distribution,
        "acme.tracker",
    )
    assert _private_module_name(distribution, "acme.tracker", "app") in sys.modules
    assert count.read_text(encoding="utf-8") == "1"


def test_named_export_selects_attribute_and_never_binds_local_mcp(
    tmp_path: Path,
    isolated_sys_modules,
) -> None:
    import mcp as sdk_mcp

    distribution = _write_wheel_payload(
        tmp_path,
        "tracker",
        "tracker",
        {
            "app": "api = object()\n",
            "mcp": "from app import api\nmcp = object()\nsupport = {'persona': 'support'}\n",
        },
    )
    entry_point = SimpleNamespace(
        name="7-tracker.mcp.support",
        value=ADAPTER_APPLICATION_EXPORT_VALUE,
        dist=distribution,
    )

    exported = load_adapter_application_export(entry_point, SimpleNamespace(name="tracker"))

    assert exported == {"persona": "support"}
    assert sys.modules.get("mcp") is sdk_mcp
    assert f"{_PRIVATE_PREFIX}{_payload_key(distribution, 'tracker')}.mcp" in sys.modules


def test_adapter_export_without_suffix_resolves_interface_attribute(
    tmp_path: Path,
    isolated_sys_modules,
) -> None:
    distribution = _write_wheel_payload(
        tmp_path,
        "tracker",
        "tracker",
        {
            "app": "api = object()\n",
            "mcp": "from app import api\nmcp = {'default': True}\n",
        },
    )

    exported = load_adapter_application_export(
        SimpleNamespace(
            name="7-tracker.mcp",
            value=ADAPTER_APPLICATION_EXPORT_VALUE,
            dist=distribution,
        ),
        SimpleNamespace(name="tracker"),
    )

    assert exported == {"default": True}


def test_missing_application_source_fails(
    tmp_path: Path,
    isolated_sys_modules,
) -> None:
    distribution = _write_wheel_payload(tmp_path, "tracker", "tracker", {})

    with pytest.raises(LookupError, match="app.py"):
        load_application_export(
            SimpleNamespace(
                name="tracker",
                value=APPLICATION_EXPORT_VALUE,
                dist=distribution,
            )
        )


def test_missing_adapter_source_fails(
    tmp_path: Path,
    isolated_sys_modules,
) -> None:
    count = tmp_path / "app-count.txt"
    distribution = _write_wheel_payload(
        tmp_path,
        "tracker",
        "tracker",
        {"app": _counting_body(count, "\napi = object()\n")},
    )

    with pytest.raises(LookupError, match="cli.py"):
        load_adapter_application_export(
            SimpleNamespace(
                name="7-tracker.cli",
                value=ADAPTER_APPLICATION_EXPORT_VALUE,
                dist=distribution,
            ),
            SimpleNamespace(name="tracker"),
        )


def test_missing_distribution_fails() -> None:
    entry_point = SimpleNamespace(name="tracker", value=APPLICATION_EXPORT_VALUE, dist=None)

    with pytest.raises(LookupError, match="distribution"):
        load_application_export(entry_point)


def test_non_canonical_application_value_fails_before_import(
    tmp_path: Path,
    isolated_sys_modules,
) -> None:
    distribution = _write_wheel_payload(
        tmp_path,
        "tracker",
        "tracker",
        {"app": "raise AssertionError('payload must not execute')\n"},
    )

    with pytest.raises(LookupError, match=re.escape(APPLICATION_EXPORT_VALUE)):
        load_application_export(SimpleNamespace(name="tracker", value="app:api", dist=distribution))


def test_non_canonical_adapter_value_fails_before_import(
    tmp_path: Path,
    isolated_sys_modules,
) -> None:
    distribution = _write_wheel_payload(
        tmp_path,
        "tracker",
        "tracker",
        {"app": "api = object()\n", "mcp": "raise AssertionError('payload must not execute')\n"},
    )

    with pytest.raises(LookupError, match=re.escape(ADAPTER_APPLICATION_EXPORT_VALUE)):
        load_adapter_application_export(
            SimpleNamespace(name="7-tracker.mcp", value="mcp_server:mcp", dist=distribution),
            SimpleNamespace(name="tracker"),
        )


@pytest.mark.skipif(os.name == "nt", reason="POSIX symlink contract")
def test_symlinked_source_file_is_rejected(
    tmp_path: Path,
    isolated_sys_modules,
) -> None:
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "app.py").write_text("api = object()\n", encoding="utf-8")
    (tmp_path / "app.py").symlink_to(outside / "app.py")
    distribution = _FakeDistribution(tmp_path, "tracker", editable=True)

    with pytest.raises(LookupError, match="symlink"):
        load_application_export(
            SimpleNamespace(
                name="tracker",
                value=APPLICATION_EXPORT_VALUE,
                dist=distribution,
            )
        )


def test_wheel_payload_escape_is_rejected(tmp_path: Path, isolated_sys_modules) -> None:
    distribution = _FakeDistribution(tmp_path, "tracker")
    outside = Path(tempfile.mkdtemp(prefix="stackemic-escape-"))
    try:
        (outside / "app.py").write_text("api = object()\n", encoding="utf-8")
        distribution.locate_file = lambda relative: outside / "app.py"

        with pytest.raises(LookupError, match="escapes"):
            load_application_export(
                SimpleNamespace(
                    name="tracker",
                    value=APPLICATION_EXPORT_VALUE,
                    dist=distribution,
                )
            )
    finally:
        shutil.rmtree(outside, ignore_errors=True)


def test_missing_export_attribute_fails(tmp_path: Path, isolated_sys_modules) -> None:
    distribution = _write_wheel_payload(tmp_path, "tracker", "tracker", {"app": "value = 1\n"})

    with pytest.raises(LookupError, match="'api'"):
        load_application_export(
            SimpleNamespace(
                name="tracker",
                value=APPLICATION_EXPORT_VALUE,
                dist=distribution,
            )
        )


def test_alias_restored_after_successful_execution(
    tmp_path: Path,
    isolated_sys_modules,
) -> None:
    preexisting = ModuleType("preexisting-app")
    sys.modules["app"] = preexisting
    distribution = _write_wheel_payload(
        tmp_path,
        "tracker",
        "tracker",
        {"app": "api = object()\n", "cli": "cli = 'native'\n"},
    )

    exported = load_adapter_application_export(
        SimpleNamespace(
            name="7-tracker.cli",
            value=ADAPTER_APPLICATION_EXPORT_VALUE,
            dist=distribution,
        ),
        SimpleNamespace(name="tracker"),
    )

    assert exported == "native"
    assert sys.modules["app"] is preexisting


def test_alias_removed_and_app_cached_after_failed_adapter_execution(
    tmp_path: Path,
    isolated_sys_modules,
) -> None:
    app_count = tmp_path / "app-count.txt"
    distribution = _write_wheel_payload(
        tmp_path,
        "tracker",
        "tracker",
        {
            "app": _counting_body(app_count, "\napi = object()\n"),
            "cli": "raise RuntimeError('boom')\n",
        },
    )
    preexisting = ModuleType("preexisting-app")
    sys.modules["app"] = preexisting

    with pytest.raises(ImportError) as excinfo:
        load_adapter_application_export(
            SimpleNamespace(
                name="7-tracker.cli",
                value=ADAPTER_APPLICATION_EXPORT_VALUE,
                dist=distribution,
            ),
            SimpleNamespace(name="tracker"),
        )

    assert isinstance(excinfo.value.__cause__, RuntimeError)
    assert sys.modules["app"] is preexisting
    assert _private_module_name(distribution, "tracker", "cli") not in sys.modules
    assert _private_module_name(distribution, "tracker", "app") in sys.modules
    assert app_count.read_text(encoding="utf-8") == "1"


def test_editable_source_root_must_be_a_directory(
    tmp_path: Path,
    isolated_sys_modules,
) -> None:
    file_root = tmp_path / "not-a-directory"
    file_root.write_text("placeholder", encoding="utf-8")
    distribution = _FakeDistribution(file_root, "tracker", editable=True)

    with pytest.raises(LookupError, match="directory"):
        load_application_export(
            SimpleNamespace(
                name="tracker",
                value=APPLICATION_EXPORT_VALUE,
                dist=distribution,
            )
        )


def test_distribution_without_canonical_name_fails(
    tmp_path: Path,
    isolated_sys_modules,
) -> None:
    distribution = _write_wheel_payload(tmp_path, "tracker", "tracker", {"app": "api = 1\n"})
    distribution.metadata = {}

    with pytest.raises(LookupError, match="canonical name"):
        load_application_export(
            SimpleNamespace(
                name="tracker",
                value=APPLICATION_EXPORT_VALUE,
                dist=distribution,
            )
        )


def test_adapter_entry_point_owner_must_match_application_name(
    tmp_path: Path,
    isolated_sys_modules,
) -> None:
    distribution = _write_wheel_payload(
        tmp_path,
        "tracker",
        "tracker",
        {"app": "api = object()\n", "cli": "cli = object()\n"},
    )

    with pytest.raises(LookupError, match="does not match installed app 'other'"):
        load_adapter_application_export(
            SimpleNamespace(
                name="7-tracker.cli",
                value=ADAPTER_APPLICATION_EXPORT_VALUE,
                dist=distribution,
            ),
            SimpleNamespace(name="other"),
        )


# --- src layout: the interface modules live in src/<package>/ ------------------------


@pytest.fixture()
def fresh_packages():
    """Remove the test packages that a src-layout test imports."""

    before = set(sys.modules)
    yield
    for name in set(sys.modules) - before:
        sys.modules.pop(name, None)


def _write_package(root: Path, package: str, modules: dict[str, str]) -> Path:
    folder = root / package
    folder.mkdir(parents=True)
    (folder / "__init__.py").write_text("", encoding="utf-8")
    for module_name, body in modules.items():
        (folder / f"{module_name}.py").write_text(body, encoding="utf-8")
    return folder


def _app_entry_point(name: str, value: str, distribution: object) -> SimpleNamespace:
    return SimpleNamespace(name=name, value=value, group="stackemic.apps", dist=distribution)


@pytest.mark.parametrize(
    ("value", "expected"),
    (
        ("shop.app:api", ("shop", "app", "api")),
        (" shop.cli:cli ", ("shop", "cli", "cli")),
        ("shop.mcp:support", ("shop", "mcp", "support")),
        (APPLICATION_EXPORT_VALUE, None),
        ("shop:api", None),
        ("shop.domains.app:api", None),
        ("shop.app", None),
        ("1shop.app:api", None),
    ),
)
def test_package_export_parses_only_src_layout_values(value: str, expected: object) -> None:
    assert file_exports.package_export(value) == expected


def test_application_package_accepts_only_the_app_module_and_api() -> None:
    assert file_exports.application_package("shop.app:api") == "shop"
    assert file_exports.application_package("shop.app:app") is None
    assert file_exports.application_package("shop.cli:api") is None
    assert file_exports.is_application_export_value(APPLICATION_EXPORT_VALUE)
    assert file_exports.is_application_export_value("shop.app:api")
    assert not file_exports.is_application_export_value("shop.cli:cli")


def test_editable_src_layout_loads_app_from_the_package(
    tmp_path: Path, fresh_packages, monkeypatch: pytest.MonkeyPatch
) -> None:
    _write_package(tmp_path / "src", "srcshop_editable", {"app": "api = 'package api'\n"})
    monkeypatch.syspath_prepend(str(tmp_path / "src"))
    distribution = _FakeDistribution(tmp_path, "srcshop", editable=True)

    exported = load_application_export(
        _app_entry_point("shop", "srcshop_editable.app:api", distribution)
    )

    assert exported == "package api"
    assert sys.modules["srcshop_editable.app"].api == "package api"
    assert "app" not in sys.modules


def test_wheel_src_layout_loads_app_from_the_distribution_package(
    tmp_path: Path, fresh_packages, monkeypatch: pytest.MonkeyPatch
) -> None:
    _write_package(tmp_path, "srcshop_wheel", {"app": "api = 'wheel api'\n"})
    monkeypatch.syspath_prepend(str(tmp_path))
    distribution = _FakeDistribution(tmp_path, "srcshop")

    exported = load_application_export(
        _app_entry_point("shop", "srcshop_wheel.app:api", distribution)
    )

    assert exported == "wheel api"


def test_src_layout_module_of_another_location_is_rejected_before_import(
    tmp_path: Path, fresh_packages, monkeypatch: pytest.MonkeyPatch
) -> None:
    executed = tmp_path / "executed.txt"
    _write_package(tmp_path / "installed", "srcshop_shadow", {"app": "api = 'installed'\n"})
    _write_package(
        tmp_path / "other",
        "srcshop_shadow",
        {"app": f"from pathlib import Path\nPath({str(executed)!r}).write_text('x')\napi = 1\n"},
    )
    monkeypatch.syspath_prepend(str(tmp_path / "other"))
    distribution = _FakeDistribution(tmp_path / "installed", "srcshop")

    with pytest.raises(LookupError, match="not to the file of its installed distribution"):
        load_application_export(_app_entry_point("shop", "srcshop_shadow.app:api", distribution))

    assert not executed.exists()


def test_src_layout_failing_app_reports_its_cause(
    tmp_path: Path, fresh_packages, monkeypatch: pytest.MonkeyPatch
) -> None:
    _write_package(tmp_path, "srcshop_broken", {"app": "raise RuntimeError('boom')\n"})
    monkeypatch.syspath_prepend(str(tmp_path))
    distribution = _FakeDistribution(tmp_path, "srcshop")

    with pytest.raises(ImportError, match="RuntimeError: boom"):
        load_application_export(_app_entry_point("shop", "srcshop_broken.app:api", distribution))


def _src_adapter_setup(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, package: str):
    _write_package(
        tmp_path,
        package,
        {
            "app": "api = object()\n",
            "cli": f"from {package}.app import api\ncli = ('cli', api)\n",
        },
    )
    monkeypatch.syspath_prepend(str(tmp_path))
    distribution = _FakeDistribution(tmp_path, "srcshop")
    distribution.entry_points = (_app_entry_point("shop", f"{package}.app:api", distribution),)
    return distribution


def test_src_layout_adapter_export_shares_the_package_app(
    tmp_path: Path, fresh_packages, monkeypatch: pytest.MonkeyPatch
) -> None:
    distribution = _src_adapter_setup(tmp_path, monkeypatch, "srcshop_adapter")
    owner = load_application_export(distribution.entry_points[0])

    target = load_adapter_application_export(
        SimpleNamespace(name="4-shop.cli", value="srcshop_adapter.cli:cli", dist=distribution),
        SimpleNamespace(name="shop"),
    )

    assert target == ("cli", owner)
    assert "app" not in sys.modules


@pytest.mark.parametrize(
    "value",
    (
        "srcshop_mismatch.mcp:cli",
        "srcshop_mismatch.cli:other",
        "other_package.cli:cli",
        ADAPTER_APPLICATION_EXPORT_VALUE,
    ),
)
def test_src_layout_adapter_value_must_name_its_package_interface_and_export(
    tmp_path: Path, fresh_packages, monkeypatch: pytest.MonkeyPatch, value: str
) -> None:
    distribution = _src_adapter_setup(tmp_path, monkeypatch, "srcshop_mismatch")

    with pytest.raises(LookupError, match="must declare 'srcshop_mismatch.cli:cli'"):
        load_adapter_application_export(
            SimpleNamespace(name="4-shop.cli", value=value, dist=distribution),
            SimpleNamespace(name="shop"),
        )


def test_package_adapter_value_of_a_flat_application_is_rejected(
    tmp_path: Path, isolated_sys_modules
) -> None:
    distribution = _write_wheel_payload(tmp_path, "tracker", "tracker", {"app": "api = 1\n"})
    distribution.entry_points = (
        _app_entry_point("tracker", APPLICATION_EXPORT_VALUE, distribution),
    )

    with pytest.raises(
        LookupError, match=re.escape(f"must declare '{ADAPTER_APPLICATION_EXPORT_VALUE}'")
    ):
        load_adapter_application_export(
            SimpleNamespace(name="7-tracker.cli", value="tracker.cli:cli", dist=distribution),
            SimpleNamespace(name="tracker"),
        )
