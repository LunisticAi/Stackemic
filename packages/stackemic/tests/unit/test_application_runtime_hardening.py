from __future__ import annotations

import json
import math
import os
import socket
import subprocess
import sys
import time
import uuid
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from stackemic.packaging.entry_points import (
    ADAPTER_APPLICATIONS_ENTRY_POINT_GROUP,
    ADAPTERS_ENTRY_POINT_GROUP,
    APPLICATIONS_ENTRY_POINT_GROUP,
    DEFAULT_ADAPTERS_ENTRY_POINT_GROUP,
    PLUGINS_ENTRY_POINT_GROUP,
)
from stackemic.runtime.application_service import (
    ApplicationRuntimeClient,
    ApplicationRuntimeError,
    ApplicationRuntimeStartupError,
    MaintenanceLeaseError,
    RuntimeStatus,
    maintenance_lease,
    stop_application_runtime,
)
from stackemic.runtime.application_service import artifact as artifact_module
from stackemic.runtime.application_service import client as runtime_client_module
from stackemic.runtime.application_service import paths as runtime_paths
from stackemic.runtime.application_service.artifact import artifact_identity
from stackemic.runtime.application_service.file_exports import (
    ADAPTER_APPLICATION_EXPORT_VALUE,
    APPLICATION_EXPORT_VALUE,
    application_payload_key,
)
from stackemic.runtime.application_service.service import ServiceLock
from stackemic.runtime.application_service.service import main as service_main

from tools.test_runtime_isolation import use_account_runtime_root, use_installed_app_identity


@pytest.fixture(autouse=True)
def _installed_apps(monkeypatch: pytest.MonkeyPatch) -> None:
    use_installed_app_identity(monkeypatch)


def test_service_module_starts_without_preimporting_itself() -> None:
    result = subprocess.run(
        [
            sys.executable,
            "-m",
            "stackemic.runtime.application_service.service",
            "--help",
        ],
        capture_output=True,
        text=True,
        timeout=30,
    )

    assert result.returncode == 0
    assert "found in sys.modules" not in result.stderr


class _Distribution:
    def __init__(
        self,
        root: Path,
        name: str,
        version: str,
        files: tuple[str, ...],
        *,
        top_levels: tuple[str, ...] = (),
    ) -> None:
        self.root = root
        self.metadata = {"Name": name}
        self.version = version
        self.files = files
        self.entry_points: tuple[object, ...] = ()
        self._top_levels = "\n".join(top_levels)

    def locate_file(self, path: str) -> Path:
        return self.root / path

    def read_text(self, filename: str) -> str | None:
        return self._top_levels if filename == "top_level.txt" else None


class _EditableDistribution(_Distribution):
    def __init__(
        self,
        root: Path,
        source_root: Path,
        name: str,
        *,
        top_levels: tuple[str, ...] = (),
        package_mapping: dict[str, Path] | None = None,
    ) -> None:
        root.mkdir(parents=True, exist_ok=True)
        finder_path = root / "__editable___finder.py"
        files = ()
        if package_mapping is not None:
            finder_path.write_text(
                f"MAPPING = { {key: str(value) for key, value in package_mapping.items()}!r}\n",
                encoding="utf-8",
            )
            files = (finder_path.name,)
        super().__init__(root, name, "1.0.0", files)
        self._path = root / f"{name}-1.0.0.dist-info"
        self._path.mkdir()
        self.entry_points = (
            SimpleNamespace(
                group=APPLICATIONS_ENTRY_POINT_GROUP,
                name=name,
                value=APPLICATION_EXPORT_VALUE,
            ),
        )
        self._direct_url = json.dumps({"dir_info": {"editable": True}, "url": source_root.as_uri()})
        self._top_levels = "\n".join(top_levels)

    def read_text(self, filename: str) -> str | None:
        if filename == "direct_url.json":
            return self._direct_url
        return self._top_levels if filename == "top_level.txt" else None


class _EditableNamespaceDistribution(_Distribution):
    def __init__(self, root: Path, source_root: Path, name: str) -> None:
        super().__init__(root, name, "1.0.0", (), top_levels=("stackemic",))
        self._path = root / f"{name}-1.0.0.dist-info"
        self._path.mkdir()
        self._direct_url = json.dumps({"dir_info": {"editable": True}, "url": source_root.as_uri()})

    def read_text(self, filename: str) -> str | None:
        if filename == "direct_url.json":
            return self._direct_url
        return super().read_text(filename)


def test_editable_source_root_decodes_platform_file_url_and_spaces(tmp_path: Path) -> None:
    source_root = tmp_path / "source with spaces"
    source_root.mkdir()
    distribution = _EditableDistribution(tmp_path, source_root, "shop")

    assert artifact_module._editable_source_root(distribution) == source_root


def test_editable_source_root_accepts_localhost_authority(tmp_path: Path) -> None:
    source_root = tmp_path / "source"
    source_root.mkdir()
    distribution = _EditableDistribution(tmp_path, source_root, "shop")
    distribution._direct_url = distribution._direct_url.replace(
        "file:///",
        "file://localhost/",
        1,
    )

    assert artifact_module._editable_source_root(distribution) == source_root


def test_editable_source_root_rejects_remote_authority(tmp_path: Path) -> None:
    source_root = tmp_path / "source"
    source_root.mkdir()
    distribution = _EditableDistribution(tmp_path, source_root, "shop")
    distribution._direct_url = distribution._direct_url.replace(
        "file:///",
        "file://example.com/",
        1,
    )

    assert artifact_module._editable_source_root(distribution) is None


def test_artifact_identity_changes_for_same_version_distribution_content(tmp_path: Path) -> None:
    package = tmp_path / "shop.py"
    package.write_text("VALUE = 1\n", encoding="utf-8")
    distribution = _Distribution(tmp_path, "shop", "1.0.0", ("shop.py",))

    before = artifact_identity((distribution,))
    package.write_text("VALUE = 2\n", encoding="utf-8")
    after = artifact_identity((distribution,))

    assert before["digest"] != after["digest"]
    assert before["distributions"][0]["version"] == after["distributions"][0]["version"]


def test_artifact_identity_reads_a_file_again_that_changed_in_the_same_clock_tick(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    package = tmp_path / "shop.py"
    package.write_text("VALUE = 1\n", encoding="utf-8")
    distribution = _Distribution(tmp_path, "shop", "1.0.0", ("shop.py",))
    now = time.time_ns()
    # Windows gives two writes within some milliseconds the same time.
    monkeypatch.setattr(artifact_module, "_file_state", lambda _path: (1, 1, 1, 10, now, now))

    before = artifact_identity((distribution,))
    package.write_text("VALUE = 2\n", encoding="utf-8")

    assert artifact_identity((distribution,))["digest"] != before["digest"]


def test_artifact_identity_records_missing_installed_files(tmp_path: Path) -> None:
    distribution = _Distribution(tmp_path, "shop", "1.0.0", ("missing.py",))

    identity = artifact_identity((distribution,))

    assert len(identity["digest"]) == 64


def _application_entry_points(name: str) -> tuple[SimpleNamespace, ...]:
    return (
        SimpleNamespace(
            group=APPLICATIONS_ENTRY_POINT_GROUP,
            name=name,
            value=APPLICATION_EXPORT_VALUE,
        ),
        SimpleNamespace(
            group=ADAPTER_APPLICATIONS_ENTRY_POINT_GROUP,
            name=f"{len(name)}-{name}.mcp",
            value=ADAPTER_APPLICATION_EXPORT_VALUE,
        ),
    )


def _wheel_application_distribution(tmp_path: Path, name: str) -> tuple[Any, Path]:
    payload = f"_stackemic_applications/{application_payload_key(name, name)}"
    files = (f"{payload}/app.py", f"{payload}/cli.py", f"{payload}/mcp.py")
    for relative in files:
        path = tmp_path / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("VALUE = 'before'\n", encoding="utf-8")
    distribution = _Distribution(tmp_path, name, "1.0.0", files)
    distribution.entry_points = _application_entry_points(name)
    return distribution, tmp_path / f"{payload}/mcp.py"


def test_artifact_identity_covers_wheel_application_payload_files(tmp_path: Path) -> None:
    distribution, mcp_payload = _wheel_application_distribution(tmp_path, "shop")

    labels = {label for label, _path in artifact_module._immutable_distribution_files(distribution)}
    payload = f"_stackemic_applications/{application_payload_key('shop', 'shop')}"
    assert labels == {f"{payload}/app.py", f"{payload}/cli.py", f"{payload}/mcp.py"}

    before = artifact_identity((distribution,))["digest"]
    mcp_payload.write_text("VALUE = 'after'\n", encoding="utf-8")

    assert artifact_identity((distribution,))["digest"] != before


def test_artifact_identity_records_missing_wheel_application_payload(tmp_path: Path) -> None:
    distribution, mcp_payload = _wheel_application_distribution(tmp_path, "shop")
    mcp_payload.unlink()

    missing = artifact_identity((distribution,))["digest"]

    assert missing == artifact_identity((distribution,))["digest"]
    mcp_payload.write_text("VALUE = 'restored'\n", encoding="utf-8")

    assert artifact_identity((distribution,))["digest"] != missing


@pytest.mark.skipif(os.name == "nt", reason="symlink semantics are POSIX-specific")
def test_artifact_identity_rejects_symlinked_wheel_application_payload(
    tmp_path: Path,
) -> None:
    distribution, mcp_payload = _wheel_application_distribution(tmp_path, "shop")
    outside = tmp_path / "outside-mcp.py"
    outside.write_text("VALUE = 'outside'\n", encoding="utf-8")
    mcp_payload.unlink()
    mcp_payload.symlink_to(outside)

    with pytest.raises(RuntimeError, match="regular non-symlink"):
        artifact_identity((distribution,))


def test_artifact_identity_ignores_the_state_folders_beside_a_database(tmp_path: Path) -> None:
    # A stored blob or a renewed certificate must not replace the runtime of a checkout.
    (tmp_path / "app.py").write_text("api = None\n", encoding="utf-8")
    for name in (
        "locker.db",
        "locker.db.network/node.key",
        "locker.db.network/membership-backups/1/admin.id",
        "locker.db.blobs/objects/0e/0e4a",
        "locker.db.backups/manifest.json",
        "data/other.sqlite3.blobs/pieces/0e4a",
    ):
        path = tmp_path / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("state", encoding="utf-8")

    labels = {label for label, _path in artifact_module._application_source_files(tmp_path)}

    assert labels == {"editable/app.py"}


def test_artifact_identity_covers_editable_application_source_files(tmp_path: Path) -> None:
    source_root = tmp_path / "project"
    source_root.mkdir()
    (source_root / "app.py").write_text("api = 'before'\n", encoding="utf-8")
    (source_root / "cli.py").write_text("cli = 'cli'\n", encoding="utf-8")
    (source_root / "mcp.py").write_text("mcp = 'before'\n", encoding="utf-8")
    (source_root / "README.md").write_text("readme\n", encoding="utf-8")
    distribution = _EditableDistribution(tmp_path / "site", source_root, "shop")

    before = artifact_identity((distribution,))["digest"]
    (source_root / "mcp.py").write_text("mcp = 'after'\n", encoding="utf-8")

    assert artifact_identity((distribution,))["digest"] != before
    labels = [label for label, _path in artifact_module._immutable_distribution_files(distribution)]
    assert "editable/app.py" in labels
    assert "editable/cli.py" in labels
    assert "editable/mcp.py" in labels
    assert not any(label.startswith("editable/README") for label in labels)

    before = artifact_identity((distribution,))["digest"]
    (source_root / "README.md").write_text("changed\n", encoding="utf-8")

    assert artifact_identity((distribution,))["digest"] == before


def test_editable_application_identity_ignores_project_state_outside_flat_runtime_sources(
    tmp_path: Path,
) -> None:
    source_root = tmp_path / "project"
    source_root.mkdir()
    (source_root / "app.py").write_text("api = object()\n", encoding="utf-8")
    (source_root / "helpers.py").write_text("VALUE = 1\n", encoding="utf-8")
    (source_root / "pyproject.toml").write_text("[project]\nname='shop'\n", encoding="utf-8")
    (source_root / "app.db").write_bytes(b"mutable database")
    venv = source_root / ".venv"
    venv.mkdir()
    (venv / "state.txt").write_text("mutable environment\n", encoding="utf-8")
    distribution = _EditableDistribution(tmp_path / "site", source_root, "shop")

    labels = {label for label, _path in artifact_module._immutable_distribution_files(distribution)}

    assert labels == {"editable/app.py", "editable/helpers.py"}
    before = artifact_identity((distribution,))["digest"]
    (source_root / "app.db").write_bytes(b"changed database")
    (venv / "state.txt").write_text("changed environment\n", encoding="utf-8")
    (source_root / "pyproject.toml").write_text("[project]\nname='changed'\n", encoding="utf-8")
    assert artifact_identity((distribution,))["digest"] == before


@pytest.mark.parametrize("out_dir", [".stackemic", "web/src/generated"])
def test_editable_application_identity_ignores_client_sync_outputs(
    tmp_path: Path,
    out_dir: str,
) -> None:
    source_root = tmp_path / "project"
    source_root.mkdir()
    (source_root / "app.py").write_text("api = object()\n", encoding="utf-8")
    output = source_root / out_dir
    output.mkdir(parents=True)
    distribution = _EditableDistribution(tmp_path / "site", source_root, "shop")

    before = artifact_identity((distribution,))
    for generation in ("first", "second"):
        (output / "stackemic.artifacts.json").write_text(
            json.dumps({"generated_at": generation, "etag": generation}),
            encoding="utf-8",
        )
        (output / "stackemic.d.ts").write_text(f"// {generation}\n", encoding="utf-8")
        after = artifact_identity((distribution,))
        assert after["digest"] == before["digest"]
        assert after["migration_manifest_identity"] == before["migration_manifest_identity"]


def test_editable_application_identity_keeps_stackemic_migration_manifests(
    tmp_path: Path,
) -> None:
    source_root = tmp_path / "project"
    manifests = source_root / ".stackemic" / "migrations"
    manifests.mkdir(parents=True)
    (source_root / "app.py").write_text("api = object()\n", encoding="utf-8")
    manifest = manifests / "shop_0001.json"
    manifest.write_text('{"revision": 1}\n', encoding="utf-8")
    distribution = _EditableDistribution(tmp_path / "site", source_root, "shop")

    before = artifact_identity((distribution,))
    manifest.write_text('{"revision": 2}\n', encoding="utf-8")
    after = artifact_identity((distribution,))

    assert after["migration_manifest_identity"] != before["migration_manifest_identity"]


def test_editable_application_identity_includes_flat_sources_with_extension_mapping(
    tmp_path: Path,
) -> None:
    source_root = tmp_path / "project"
    source_root.mkdir()
    app = source_root / "app.py"
    app.write_text("api = 'before'\n", encoding="utf-8")
    package = source_root / "src" / "plugin_contents"
    package.mkdir(parents=True)
    (package / "__init__.py").write_text("VALUE = 1\n", encoding="utf-8")
    distribution = _EditableDistribution(
        tmp_path / "site",
        source_root,
        "shop",
        package_mapping={"plugin_contents": package},
    )

    labels = {label for label, _path in artifact_module._immutable_distribution_files(distribution)}

    assert "editable/app.py" in labels
    assert "editable/plugin_contents/__init__.py" in labels
    before = artifact_identity((distribution,))["digest"]
    app.write_text("api = 'after'\n", encoding="utf-8")
    assert artifact_identity((distribution,))["digest"] != before


def test_entry_point_module_discovery_excludes_application_resolver_values(
    tmp_path: Path,
) -> None:
    distribution = _Distribution(tmp_path, "shop", "1.0.0", ())
    distribution.entry_points = _application_entry_points("shop")

    assert artifact_module._extension_entry_point_modules(distribution) == ()
    assert artifact_module._distribution_owns_namespace(distribution, "stackemic") is False

    extension = _Distribution(tmp_path, "shop-tools", "1.0.0", ())
    extension.entry_points = (
        SimpleNamespace(
            group=PLUGINS_ENTRY_POINT_GROUP,
            name="shop",
            value="shop_plugin:Plugin",
        ),
    )

    assert artifact_module._extension_entry_point_modules(extension) == ("shop_plugin",)
    assert artifact_module._distribution_owns_namespace(extension, "stackemic") is False


def test_editable_artifact_identity_covers_non_entry_point_modules(tmp_path: Path) -> None:
    source_root = tmp_path / "source"
    package = source_root / "shop"
    package.mkdir(parents=True)
    (package / "__init__.py").write_text("", encoding="utf-8")
    (package / "entrypoint.py").write_text(
        "from .configuration_runtime import SETTINGS\n", encoding="utf-8"
    )
    configuration = package / "configuration_runtime.py"
    configuration.write_text("SETTINGS = {'workers': 1}\n", encoding="utf-8")
    distribution = _EditableDistribution(tmp_path, source_root, "shop")

    before = artifact_identity((distribution,))["digest"]
    configuration.write_text("SETTINGS = {'workers': 2}\n", encoding="utf-8")

    assert artifact_identity((distribution,))["digest"] != before


def test_editable_artifact_identity_covers_imported_sibling_packages(tmp_path: Path) -> None:
    source_root = tmp_path / "source"
    package = source_root / "shop"
    shared = source_root / "shared_configuration"
    package.mkdir(parents=True)
    shared.mkdir()
    (package / "__init__.py").write_text("", encoding="utf-8")
    (package / "entrypoint.py").write_text(
        "from shared_configuration import SETTINGS\n", encoding="utf-8"
    )
    (shared / "__init__.py").write_text("SETTINGS = {'workers': 1}\n", encoding="utf-8")
    distribution = _EditableDistribution(
        tmp_path,
        source_root,
        "shop",
        top_levels=("shop", "shared_configuration"),
    )

    before = artifact_identity((distribution,))["digest"]
    (shared / "__init__.py").write_text("SETTINGS = {'workers': 2}\n", encoding="utf-8")

    assert artifact_identity((distribution,))["digest"] != before


def test_editable_artifact_identity_uses_explicit_package_mapping(tmp_path: Path) -> None:
    source_root = tmp_path / "project"
    package_root = source_root / "src"
    package = package_root / "plugin_contents"
    package.mkdir(parents=True)
    (package / "__init__.py").write_text("", encoding="utf-8")
    runtime = package / "runtime.py"
    runtime.write_text("VALUE = 1\n", encoding="utf-8")
    distribution = _EditableDistribution(
        tmp_path / "site",
        source_root,
        "stackemic-auth",
        package_mapping={"stackemic.plugins.auth": package},
    )

    before = artifact_identity((distribution,))["digest"]
    runtime.write_text("VALUE = 2\n", encoding="utf-8")

    assert artifact_identity((distribution,))["digest"] != before


def test_editable_artifact_identity_covers_all_mapped_sibling_packages(
    tmp_path: Path,
) -> None:
    source_root = tmp_path / "project"
    package_root = source_root / "src"
    primary = package_root / "plugin_contents"
    sibling = package_root / "shared_contents"
    primary.mkdir(parents=True)
    sibling.mkdir(parents=True)
    (primary / "__init__.py").write_text("", encoding="utf-8")
    (primary / "entrypoint.py").write_text("VALUE = 1\n", encoding="utf-8")
    sibling_file = sibling / "__init__.py"
    sibling_file.write_text("VALUE = 1\n", encoding="utf-8")
    distribution = _EditableDistribution(
        tmp_path / "site",
        source_root,
        "stackemic-auth",
        package_mapping={
            "plugin_contents": primary,
            "shared_contents": sibling,
        },
    )

    before = artifact_identity((distribution,))["digest"]
    sibling_file.write_text("VALUE = 2\n", encoding="utf-8")

    assert artifact_identity((distribution,))["digest"] != before
    labels = [
        label
        for label, _path in artifact_module._immutable_distribution_files(distribution)
        if label.startswith("editable/")
    ]
    assert len(labels) == len(set(labels))
    assert any(label.startswith("editable/plugin_contents/") for label in labels)
    assert any(label.startswith("editable/shared_contents/") for label in labels)


@pytest.mark.skipif(os.name == "nt", reason="symlink semantics are POSIX-specific")
def test_application_sources_ignore_a_linked_environment_and_reject_linked_code(
    tmp_path: Path,
) -> None:
    from stackemic.runtime.application_service.artifact import _application_source_files

    root = tmp_path / "project"
    root.mkdir()
    (root / "app.py").write_text("api = None\n")
    environment = tmp_path / "shared-venv"
    environment.mkdir()
    (root / ".venv").symlink_to(environment, target_is_directory=True)

    assert _application_source_files(root) == [("editable/app.py", root / "app.py")]

    (root / "linked.py").symlink_to(root / "app.py")
    with pytest.raises(RuntimeError, match="must not contain symlinks"):
        _application_source_files(root)


@pytest.mark.skipif(os.name == "nt", reason="symlink semantics are POSIX-specific")
def test_editable_package_mapping_rejects_symlinked_ancestor(tmp_path: Path) -> None:
    source_root = tmp_path / "project"
    outside_root = tmp_path / "outside"
    outside_package = outside_root / "plugin_contents"
    outside_package.mkdir(parents=True)
    (outside_package / "__init__.py").write_text("", encoding="utf-8")
    (outside_package / "entrypoint.py").write_text("VALUE = 1\n", encoding="utf-8")
    source_root.mkdir()
    (source_root / "src").symlink_to(outside_root, target_is_directory=True)
    distribution = _EditableDistribution(
        tmp_path / "site",
        source_root,
        "stackemic-auth",
        package_mapping={"plugin_contents": source_root / "src" / "plugin_contents"},
    )

    with pytest.raises(RuntimeError, match="symlink"):
        artifact_identity((distribution,))


def _editable_plugin_source(root: Path) -> Path:
    package = root / "src" / "plugin_contents"
    package.mkdir(parents=True)
    (package / "__init__.py").write_text("", encoding="utf-8")
    (package / "entrypoint.py").write_text("VALUE = 1\n", encoding="utf-8")
    return package


@pytest.mark.skipif(os.name == "nt", reason="symlink semantics are POSIX-specific")
def test_editable_package_mapping_accepts_symlinked_parent_folder(tmp_path: Path) -> None:
    real_parent = tmp_path / "real"
    source_root = real_parent / "project"
    package = _editable_plugin_source(source_root)
    linked_parent = tmp_path / "linked"
    linked_parent.symlink_to(real_parent, target_is_directory=True)
    linked = _EditableDistribution(
        tmp_path / "linked-site",
        linked_parent / "project",
        "stackemic-auth",
        package_mapping={"plugin_contents": package},
    )
    direct = _EditableDistribution(
        tmp_path / "direct-site",
        source_root,
        "stackemic-auth",
        package_mapping={"plugin_contents": package},
    )

    resolved_root = artifact_module._editable_source_root(linked)

    assert resolved_root == source_root
    assert artifact_module._editable_package_mappings(linked, resolved_root) == {
        "plugin_contents": package
    }
    assert artifact_identity((linked,))["digest"] == artifact_identity((direct,))["digest"]


@pytest.mark.skipif(sys.platform != "darwin", reason="macOS exposes /var as a symlink")
def test_editable_package_mapping_accepts_macos_private_temporary_folder(
    tmp_path: Path,
) -> None:
    source_root = tmp_path / "project"
    package = _editable_plugin_source(source_root)
    assert str(source_root).startswith("/private/var/")
    distribution = _EditableDistribution(
        tmp_path / "site",
        Path(str(source_root).removeprefix("/private")),
        "stackemic-auth",
        package_mapping={"plugin_contents": package},
    )

    resolved_root = artifact_module._editable_source_root(distribution)

    assert resolved_root == source_root
    assert artifact_module._editable_package_mappings(distribution, resolved_root) == {
        "plugin_contents": package
    }


@pytest.mark.skipif(os.name == "nt", reason="symlink semantics are POSIX-specific")
def test_editable_package_mapping_outside_resolved_source_root_still_escapes(
    tmp_path: Path,
) -> None:
    real_parent = tmp_path / "real"
    (real_parent / "project").mkdir(parents=True)
    outside_package = _editable_plugin_source(real_parent / "outside")
    linked_parent = tmp_path / "linked"
    linked_parent.symlink_to(real_parent, target_is_directory=True)
    distribution = _EditableDistribution(
        tmp_path / "site",
        linked_parent / "project",
        "stackemic-auth",
        package_mapping={"plugin_contents": outside_package},
    )

    with pytest.raises(RuntimeError, match="escapes its source root") as raised:
        artifact_identity((distribution,))

    message = str(raised.value)
    assert str(outside_package) in message
    assert str(linked_parent / "project") in message
    assert str(real_parent / "project") in message


@pytest.mark.skipif(os.name == "nt", reason="symlink semantics are POSIX-specific")
def test_editable_source_root_link_gives_the_identity_of_the_real_folder(
    tmp_path: Path,
) -> None:
    """A worktree folder reaches a sibling checkout through a link: same source, same identity."""

    source_root = tmp_path / "project"
    package = _editable_plugin_source(source_root)
    linked_root = tmp_path / "trees" / "project"
    linked_root.parent.mkdir()
    linked_root.symlink_to(source_root, target_is_directory=True)
    through_link = _EditableDistribution(
        tmp_path / "site-link",
        linked_root,
        "stackemic-auth",
        package_mapping={"plugin_contents": package},
    )
    through_real_path = _EditableDistribution(
        tmp_path / "site-real",
        source_root,
        "stackemic-auth",
        package_mapping={"plugin_contents": package},
    )
    finder_through_link = _EditableDistribution(
        tmp_path / "site-finder",
        linked_root,
        "stackemic-auth",
        package_mapping={"plugin_contents": linked_root / package.relative_to(source_root)},
    )

    resolved_root = artifact_module._editable_source_root(through_link)
    assert resolved_root == source_root.resolve()
    assert artifact_identity((through_link,)) == artifact_identity((through_real_path,))
    assert artifact_module._editable_package_mappings(finder_through_link, resolved_root) == {
        "plugin_contents": package.resolve()
    }


@pytest.mark.skipif(os.name == "nt", reason="symlink semantics are POSIX-specific")
@pytest.mark.parametrize("target", ["missing", "file"])
def test_editable_source_root_link_to_no_folder_is_refused(tmp_path: Path, target: str) -> None:
    destination = tmp_path / "destination"
    if target == "file":
        destination.write_text("not a folder\n", encoding="utf-8")
    linked_root = tmp_path / "linked-project"
    linked_root.symlink_to(destination)
    distribution = _EditableDistribution(tmp_path / "site", linked_root, "shop")

    with pytest.raises(RuntimeError, match="must be a directory") as raised:
        artifact_module._editable_source_root(distribution)

    assert str(linked_root) in str(raised.value)


@pytest.mark.parametrize(
    "relative",
    [
        "AGENTS.md",
        "CLAUDE.md",
        "README.md",
        "docs/guide.md",
        ".docsdoc/generated-docs/guide.md",
        "generated-docs/guide.md",
        "tests/test_app.py",
    ],
)
def test_editable_artifact_identity_excludes_non_runtime_files(
    relative: str,
    tmp_path: Path,
) -> None:
    source_root = tmp_path / "source"
    package = source_root / "shop"
    package.mkdir(parents=True)
    (package / "__init__.py").write_text("", encoding="utf-8")
    candidate = package / relative
    candidate.parent.mkdir(parents=True, exist_ok=True)
    candidate.write_text("before\n", encoding="utf-8")
    distribution = _EditableDistribution(tmp_path, source_root, "shop")

    before = artifact_identity((distribution,))["digest"]
    candidate.write_text("after\n", encoding="utf-8")

    assert artifact_identity((distribution,))["digest"] == before


@pytest.mark.parametrize(
    "relative",
    [
        "runtime.py",
        "settings.json",
        "settings.toml",
        "schema.sql",
        "templates/page.jinja",
        "prompts/system.md",
        "schemas/app.json",
        "migrations/001.sql",
    ],
)
def test_editable_artifact_identity_keeps_runtime_package_data(
    relative: str,
    tmp_path: Path,
) -> None:
    source_root = tmp_path / "source"
    package = source_root / "shop"
    package.mkdir(parents=True)
    (package / "__init__.py").write_text("", encoding="utf-8")
    candidate = package / relative
    candidate.parent.mkdir(parents=True, exist_ok=True)
    candidate.write_text("before\n", encoding="utf-8")
    distribution = _EditableDistribution(tmp_path, source_root, "shop")

    before = artifact_identity((distribution,))["digest"]
    candidate.write_text("after\n", encoding="utf-8")

    assert artifact_identity((distribution,))["digest"] != before


def test_installed_distribution_without_file_manifest_is_rejected(tmp_path: Path) -> None:
    distribution = _Distribution(tmp_path, "shop", "1.0.0", ())

    with pytest.raises(RuntimeError, match="does not expose a file manifest"):
        artifact_identity((distribution,))


def test_entry_point_module_requirement_rejects_missing_editable_top_level(
    tmp_path: Path,
) -> None:
    source_root = tmp_path / "source"
    source_root.mkdir()
    distribution = _EditableDistribution(tmp_path, source_root, "shop")
    distribution.entry_points = (
        SimpleNamespace(
            group=PLUGINS_ENTRY_POINT_GROUP,
            name="shop",
            value="missing_shop.plugin:Plugin",
        ),
    )

    with pytest.raises(RuntimeError, match="top-level module 'missing_shop' is missing"):
        artifact_identity((distribution,))


def test_editable_artifact_discovery_does_not_import_package_parent(tmp_path: Path) -> None:
    source_root = tmp_path / "source"
    package = source_root / "unsafe_app"
    package.mkdir(parents=True)
    (package / "__init__.py").write_text(
        "raise RuntimeError('package parent imported')\n", encoding="utf-8"
    )
    (package / "entrypoint.py").write_text("def create_app(): pass\n", encoding="utf-8")
    distribution = _EditableDistribution(tmp_path, source_root, "unsafe-app")

    identity = artifact_identity((distribution,))

    assert len(identity["digest"]) == 64


def test_artifact_identity_rejects_canonical_distribution_name_collisions(
    tmp_path: Path,
) -> None:
    first_root = tmp_path / "first"
    second_root = tmp_path / "second"
    first_root.mkdir()
    second_root.mkdir()
    (first_root / "shop.py").write_text("VALUE = 1\n", encoding="utf-8")
    (second_root / "shop.py").write_text("VALUE = 2\n", encoding="utf-8")

    with pytest.raises(RuntimeError, match="canonical name collision"):
        artifact_identity(
            (
                _Distribution(first_root, "Shop_App", "1.0.0", ("shop.py",)),
                _Distribution(second_root, "shop-app", "1.0.0", ("shop.py",)),
            )
        )


def test_core_distribution_selection_ignores_cwd_shadow_metadata(tmp_path: Path) -> None:
    package_root = tmp_path / "project/src/stackemic"
    package_root.mkdir(parents=True)
    shadow_root = tmp_path / "shadow"
    shadow_root.mkdir()
    shadow = _Distribution(shadow_root, "stackemic-core", "0.3.0", ())
    shadow._path = shadow_root / "stackemic.egg-info"
    site_root = tmp_path / "site"
    site_root.mkdir()
    editable = _EditableDistribution(
        site_root,
        tmp_path / "project",
        "stackemic-core",
    )

    selected = artifact_module._core_distribution((shadow, editable), package_root=package_root)

    assert selected is editable


@pytest.mark.skipif(os.name == "nt", reason="symlink semantics are POSIX-specific")
def test_core_distribution_selection_accepts_symlinked_parent_folder(tmp_path: Path) -> None:
    real_parent = tmp_path / "real"
    package_root = real_parent / "project/src/stackemic"
    package_root.mkdir(parents=True)
    linked_parent = tmp_path / "linked"
    linked_parent.symlink_to(real_parent, target_is_directory=True)
    editable = _EditableDistribution(
        tmp_path / "site",
        linked_parent / "project",
        "stackemic-core",
    )

    selected = artifact_module._core_distribution((editable,), package_root=package_root)

    assert selected is editable


def test_participating_distributions_include_installed_shared_namespace_owners(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    distributions = []
    for name in ("stackemic-audit", "stackemic-webmcp", "stackemic-lancedb"):
        relative = f"stackemic/{name}.py"
        source = tmp_path / relative
        source.parent.mkdir(exist_ok=True)
        source.write_text(f"OWNER = {name!r}\n", encoding="utf-8")
        distributions.append(
            _Distribution(
                tmp_path,
                name,
                "0.3.0",
                (relative,),
            )
        )

    def no_app(_app_name: str) -> object:
        raise artifact_module.InstalledAppNotFound("missing")

    monkeypatch.setattr(artifact_module.metadata, "distributions", lambda: tuple(distributions))
    monkeypatch.setattr(artifact_module, "find_app_entry_point", no_app)
    monkeypatch.setattr(artifact_module, "_core_distribution", lambda _distributions: None)

    selected = artifact_module._participating_distributions("missing")

    assert {artifact_module._distribution_name(distribution) for distribution in selected} == {
        "stackemic-audit",
        "stackemic-webmcp",
        "stackemic-lancedb",
    }


def test_participating_distributions_preserve_authoritative_core_owner(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    authoritative = _Distribution(
        tmp_path,
        "stackemic-core",
        "0.3.0",
        ("stackemic/authoritative.py",),
    )
    shadow = _Distribution(
        tmp_path,
        "stackemic-core",
        "0.3.0",
        ("stackemic/shadow.py",),
    )
    (tmp_path / "stackemic").mkdir()
    (tmp_path / "stackemic/authoritative.py").write_text("OWNER = 'loaded'\n", encoding="utf-8")
    (tmp_path / "stackemic/shadow.py").write_text("OWNER = 'shadow'\n", encoding="utf-8")

    def no_app(_app_name: str) -> object:
        raise artifact_module.InstalledAppNotFound("missing")

    monkeypatch.setattr(artifact_module.metadata, "distributions", lambda: (shadow, authoritative))
    monkeypatch.setattr(artifact_module, "find_app_entry_point", no_app)
    monkeypatch.setattr(artifact_module, "_core_distribution", lambda _distributions: authoritative)

    selected = artifact_module._participating_distributions("missing")

    assert selected == (authoritative,)


def test_participating_distributions_include_editable_shared_namespace_owner(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    source_root = tmp_path / "source"
    package = source_root / "stackemic"
    package.mkdir(parents=True)
    source = package / "owner.py"
    source.write_text("OWNER = 'before'\n", encoding="utf-8")
    distribution = _EditableNamespaceDistribution(tmp_path, source_root, "stackemic-webmcp")

    def no_app(_app_name: str) -> object:
        raise artifact_module.InstalledAppNotFound("missing")

    monkeypatch.setattr(artifact_module.metadata, "distributions", lambda: (distribution,))
    monkeypatch.setattr(artifact_module, "find_app_entry_point", no_app)
    monkeypatch.setattr(artifact_module, "_core_distribution", lambda _distributions: None)

    selected = artifact_module._participating_distributions("missing")
    before = artifact_identity(selected)["digest"]
    source.write_text("OWNER = 'after'\n", encoding="utf-8")

    assert selected == (distribution,)
    assert artifact_identity(selected)["digest"] != before


class _EditableRequirement(_Distribution):
    """An editable library installed through a ``.pth`` path, without entry points."""

    def __init__(
        self,
        root: Path,
        source_root: Path,
        name: str,
        *,
        requires: tuple[str, ...] = (),
        import_root: Path | None = None,
    ) -> None:
        root.mkdir(parents=True, exist_ok=True)
        pth = root / f"_editable_impl_{name.replace('-', '_')}.pth"
        pth.write_text(f"{import_root or source_root / 'src'}\n", encoding="utf-8")
        super().__init__(root, name, "1.0.0", (pth.name,))
        self._path = root / f"{name}-1.0.0.dist-info"
        self._path.mkdir()
        self.requires = list(requires)
        self._direct_url = json.dumps({"dir_info": {"editable": True}, "url": source_root.as_uri()})

    def read_text(self, filename: str) -> str | None:
        if filename == "direct_url.json":
            return self._direct_url
        return super().read_text(filename)


def _workspace_package(root: Path, module: str) -> Path:
    package = root / "src" / module
    package.mkdir(parents=True)
    (package / "__init__.py").write_text("", encoding="utf-8")
    (package / "stack.py").write_text("ENDPOINT = 'before'\n", encoding="utf-8")
    (root / "tests").mkdir()
    (root / "tests" / "test_stack.py").write_text("def test(): pass\n", encoding="utf-8")
    (root / "README.md").write_text("readme\n", encoding="utf-8")
    return package / "stack.py"


def _application_with_requirements(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    *,
    requires: tuple[str, ...],
    installed: tuple[Any, ...],
) -> _EditableDistribution:
    app_root = tmp_path / "workbench"
    app_root.mkdir()
    (app_root / "app.py").write_text("api = 'app'\n", encoding="utf-8")
    application = _EditableDistribution(tmp_path / "site-app", app_root, "shop-workbench")
    application.requires = list(requires)
    monkeypatch.setattr(
        artifact_module.metadata,
        "distributions",
        lambda: (application, *installed),
    )
    monkeypatch.setattr(
        artifact_module,
        "find_app_entry_point",
        lambda _app_name: SimpleNamespace(dist=application),
    )
    monkeypatch.setattr(artifact_module, "_core_distribution", lambda _distributions: None)
    return application


def test_editable_requirements_of_the_application_change_its_identity(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    server_root = tmp_path / "server"
    stack = _workspace_package(server_root, "shop_server")
    server = _EditableRequirement(tmp_path / "site-server", server_root, "shop-server")
    unrelated_root = tmp_path / "unrelated"
    _workspace_package(unrelated_root, "unrelated")
    unrelated = _EditableRequirement(tmp_path / "site-unrelated", unrelated_root, "unrelated")
    _application_with_requirements(
        tmp_path,
        monkeypatch,
        requires=("Shop_Server>=1.0",),
        installed=(server, unrelated),
    )

    selected = artifact_module._participating_distributions("shop")
    names = {artifact_module._distribution_name(item) for item in selected}
    before = artifact_identity(selected)["digest"]
    (server_root / "tests" / "test_stack.py").write_text("def test(): 1\n", encoding="utf-8")
    (server_root / "README.md").write_text("changed\n", encoding="utf-8")
    unchanged = artifact_identity(selected)["digest"]
    stack.write_text("ENDPOINT = 'fixed'\n", encoding="utf-8")

    assert names == {"shop-workbench", "shop-server"}
    assert unchanged == before
    assert artifact_identity(selected)["digest"] != before
    labels = [label for label, _path in artifact_module._immutable_distribution_files(server)]
    assert "editable/shop_server/stack.py" in labels
    assert not any("test_stack" in label or "README" in label for label in labels)


def test_application_identity_follows_transitive_and_extra_editable_requirements(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def editable(name: str, requires: tuple[str, ...] = ()) -> _EditableRequirement:
        root = tmp_path / name
        _workspace_package(root, name.replace("-", "_"))
        return _EditableRequirement(tmp_path / f"site-{name}", root, name, requires=requires)

    core = editable("shop-core")
    optional = editable("shop-optional")
    excluded = editable("shop-excluded")
    api = editable(
        "shop-api",
        requires=(
            "shop-core",
            'shop-optional; extra == "full"',
            'shop-excluded; extra == "never"',
        ),
    )
    _application_with_requirements(
        tmp_path,
        monkeypatch,
        requires=('shop-api[full]; python_version >= "3.0"', "not-installed>=1"),
        installed=(api, core, optional, excluded),
    )

    selected = artifact_module._participating_distributions("shop")

    assert {artifact_module._distribution_name(item) for item in selected} == {
        "shop-workbench",
        "shop-api",
        "shop-core",
        "shop-optional",
    }


def test_editable_requirement_ignores_import_roots_outside_its_source(
    tmp_path: Path,
) -> None:
    server_root = tmp_path / "server"
    _workspace_package(server_root, "shop_server")
    outside = tmp_path / "elsewhere"
    outside.mkdir()
    (outside / "secret.py").write_text("TOKEN = 1\n", encoding="utf-8")
    server = _EditableRequirement(
        tmp_path / "site-server",
        server_root,
        "shop-server",
        import_root=outside,
    )

    labels = [label for label, _path in artifact_module._immutable_distribution_files(server)]

    assert "editable/shop_server/stack.py" in labels
    assert not any("secret" in label for label in labels)


def test_artifact_identity_reuses_unchanged_file_digests_and_invalidates_changes(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    source = tmp_path / "shop.py"
    source.write_text("VALUE = 1\n", encoding="utf-8")
    distribution = _Distribution(tmp_path, "shop", "1.0.0", ("shop.py",))
    artifact_module._FILE_DIGEST_CACHE.clear()
    original = artifact_module._digest_file_contents
    hashed: list[Path] = []

    def record(path: Path) -> str:
        hashed.append(path)
        return original(path)

    monkeypatch.setattr(artifact_module, "_digest_file_contents", record)
    # The file is old enough for the cache.
    monkeypatch.setattr(artifact_module, "_CLOCK_STEP_NANOSECONDS", 0)
    before = artifact_identity((distribution,))["digest"]
    assert hashed == [source]

    assert artifact_identity((distribution,))["digest"] == before
    assert hashed == [source]

    source.write_text("VALUE = 2\n", encoding="utf-8")
    os.utime(source, ns=(1, 1))
    assert artifact_identity((distribution,))["digest"] != before
    assert hashed == [source, source]


@pytest.mark.parametrize(
    ("distribution_name", "group"),
    [
        ("stackemic-core", None),
        ("stackemic-fastmcp", ADAPTERS_ENTRY_POINT_GROUP),
        ("shop-default", DEFAULT_ADAPTERS_ENTRY_POINT_GROUP),
        ("shop-plugin", PLUGINS_ENTRY_POINT_GROUP),
    ],
)
def test_artifact_identity_covers_core_adapters_and_plugins(
    distribution_name: str,
    group: str | None,
    tmp_path: Path,
) -> None:
    source = tmp_path / f"{distribution_name}.py"
    source.write_text("VALUE = 'before'\n", encoding="utf-8")
    distribution = _Distribution(tmp_path, distribution_name, "0.3.0", (source.name,))
    if group is not None:
        distribution.entry_points = (
            SimpleNamespace(
                group=group,
                name=distribution_name,
                value=f"{distribution_name.replace('-', '_')}.entry:Target",
            ),
        )

    before = artifact_identity((distribution,))["digest"]
    source.write_text("VALUE = 'after'\n", encoding="utf-8")

    assert artifact_identity((distribution,))["digest"] != before


def test_runtime_timeouts_must_be_finite_and_positive() -> None:
    for timeout in (0.0, -1.0, math.inf, math.nan):
        with pytest.raises(ValueError, match="finite and positive"):
            ApplicationRuntimeClient(app_name="shop", startup_timeout_seconds=timeout)
        with pytest.raises(ValueError, match="finite and positive"):
            ApplicationRuntimeClient(app_name="shop", request_timeout_seconds=timeout)


def test_runtime_process_start_time_must_be_finite_positive_number() -> None:
    for value in (True, False, 0, -1, math.inf, math.nan, "1"):
        assert ApplicationRuntimeClient._positive_float(value) is None

    assert ApplicationRuntimeClient._positive_float(1) == 1.0


def test_live_unreachable_runtime_is_not_reported_absent(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    use_account_runtime_root(monkeypatch, tmp_path)
    client = ApplicationRuntimeClient(app_name="shop", request_timeout_seconds=0.1)
    owner = ServiceLock(runtime_paths.service_lock_file(client.home))
    assert owner.acquire() is True
    monkeypatch.setattr(
        client,
        "_probe_ready",
        lambda **_kwargs: (_ for _ in ()).throw(ApplicationRuntimeError("unreachable")),
    )
    try:
        observation = client.observe(timeout_seconds=5.0)
    finally:
        owner.release()

    assert observation.status is RuntimeStatus.ACTIVE_UNREACHABLE
    assert observation.lock_held is True
    assert observation.lock_owner_pid == os.getpid()


def test_reachable_stale_endpoint_without_service_lock_is_absent(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    use_account_runtime_root(monkeypatch, tmp_path)
    client = ApplicationRuntimeClient(app_name="shop", request_timeout_seconds=0.1)
    client.home.mkdir(parents=True)
    client.home.chmod(0o700)
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as listener:
        listener.bind(("127.0.0.1", 0))
        listener.listen()
        runtime_paths.service_endpoint_file(client.home).write_text(
            json.dumps({"host": "127.0.0.1", "port": listener.getsockname()[1]}),
            encoding="utf-8",
        )
        runtime_paths.service_endpoint_file(client.home).chmod(0o600)
        monkeypatch.setattr(client, "_probe_ready", lambda **_kwargs: None)

        observation = client.observe(timeout_seconds=5.0)

    assert observation.status is RuntimeStatus.ABSENT
    assert observation.lock_held is False
    assert observation.endpoint_available is True


def test_invalid_endpoint_metadata_returns_precise_startup_error(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    use_account_runtime_root(monkeypatch, tmp_path)
    client = ApplicationRuntimeClient(app_name="shop", startup_timeout_seconds=5.0)
    client.home.mkdir(parents=True)
    client.home.chmod(0o700)
    runtime_paths.service_endpoint_file(client.home).write_text("not-json", encoding="utf-8")
    runtime_paths.service_endpoint_file(client.home).chmod(0o600)
    monkeypatch.setattr(client, "_probe_ready", lambda **_kwargs: None)

    with pytest.raises(ApplicationRuntimeStartupError) as raised:
        client.ensure_running()

    assert raised.value.code == "application_runtime_endpoint_metadata_invalid"
    assert raised.value.evidence["endpoint_state"] == "malformed"


def test_stale_service_lock_payload_after_owner_exit_is_absent(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    use_account_runtime_root(monkeypatch, tmp_path)
    client = ApplicationRuntimeClient(app_name="shop", request_timeout_seconds=2.0)
    client.home.mkdir(parents=True)
    client.home.chmod(0o700)
    script = """
import os
import sys
import time
from pathlib import Path
from stackemic.runtime.application_service.service_lock import ServiceLock

lock = ServiceLock(Path(sys.argv[1]))
assert lock.acquire()
print(os.getpid(), flush=True)
time.sleep(30)
"""
    process = subprocess.Popen(
        [sys.executable, "-c", script, str(runtime_paths.service_lock_file(client.home))],
        stdout=subprocess.PIPE,
        text=True,
    )
    try:
        assert process.stdout is not None
        # On Windows the interpreter of a virtual environment is a launcher with its own pid.
        reported_pid = int(process.stdout.readline())
        owner_pid = int(runtime_paths.service_lock_file(client.home).read_text(encoding="ascii"))
        assert owner_pid == reported_pid
    finally:
        with process:
            process.terminate()
            process.wait(timeout=10)

    observation = client.observe(timeout_seconds=2.0)

    assert observation.status is RuntimeStatus.ABSENT
    assert observation.lock_held is False
    assert observation.lock_owner_pid == owner_pid


def test_expired_observation_is_not_reported_absent(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from stackemic.runtime.application_service import client as runtime_client

    use_account_runtime_root(monkeypatch, tmp_path)
    client = ApplicationRuntimeClient(app_name="shop", request_timeout_seconds=0.1)
    monkeypatch.setattr(
        client,
        "_probe_ready",
        lambda **_kwargs: (_ for _ in ()).throw(
            ApplicationRuntimeError("Application runtime operation reached its deadline.")
        ),
    )
    ticks = iter((0.0, 0.1))
    monkeypatch.setattr(
        runtime_client,
        "time",
        type("DeadlineClock", (), {"monotonic": staticmethod(lambda: next(ticks))}),
    )

    with pytest.raises(ApplicationRuntimeError, match="reached its deadline"):
        client.observe(timeout_seconds=0.1)


def test_process_access_denied_is_not_reported_as_exit(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from stackemic.runtime.application_service import client as runtime_client

    def denied(_pid: int):
        raise runtime_client.psutil.AccessDenied()

    monkeypatch.setattr(runtime_client.psutil, "Process", denied)

    with pytest.raises(ApplicationRuntimeError, match="could not be proven"):
        ApplicationRuntimeClient.process_matches(1234, 1.0)


def test_maintenance_lease_prevents_runtime_startup(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.chdir(tmp_path)
    use_account_runtime_root(monkeypatch, tmp_path)
    resolved: list[str] = []
    monkeypatch.setattr(
        "stackemic.runtime.application_service.app_registry.resolve_app",
        lambda app: resolved.append(app),
    )

    startup_attempt = str(uuid.uuid4())
    with maintenance_lease("shop", timeout_seconds=10.0):
        assert service_main(["--app", "shop", "--startup-attempt", startup_attempt]) == 1

    assert resolved == []
    error = runtime_paths.startup_error_file(runtime_paths.runtime_home("shop")).read_text(
        encoding="utf-8"
    )
    payload = json.loads(error)
    assert "maintenance lease" in payload["message"].lower()
    assert payload["startup_attempt_id"] == startup_attempt
    assert payload["code"] == "application_runtime_maintenance_unavailable"


def test_runtime_startup_that_loses_to_a_starting_runtime_exits_as_a_lock_loser(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.chdir(tmp_path)
    use_account_runtime_root(monkeypatch, tmp_path)
    resolved: list[str] = []
    monkeypatch.setattr(
        "stackemic.runtime.application_service.app_registry.resolve_app",
        lambda app: resolved.append(app),
    )
    home = runtime_paths.runtime_home("shop")
    home.mkdir(mode=0o700, parents=True, exist_ok=True)
    home.chmod(0o700)
    winner_lock = ServiceLock(runtime_paths.service_lock_file(home))
    assert winner_lock.acquire()
    try:
        with maintenance_lease("shop", timeout_seconds=10.0):
            assert service_main(["--app", "shop", "--startup-attempt", str(uuid.uuid4())]) == 0
    finally:
        winner_lock.release()

    assert resolved == []
    assert not runtime_paths.startup_error_file(home).exists()


_FACTORY_CAUSE = {
    "type": "RuntimeError",
    "message": "factory failed",
    "chain": [{"type": "RuntimeError", "message": "factory failed"}],
    "traceback": "RuntimeError: factory failed\n",
}


def test_client_accepts_only_matching_startup_attempt_error(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    use_account_runtime_root(monkeypatch, tmp_path)
    client = ApplicationRuntimeClient(app_name="shop")
    client.home.mkdir(parents=True)
    client.home.chmod(0o700)
    startup_attempt = str(uuid.uuid4())
    error_path = runtime_paths.startup_error_file(client.home)
    error_path.write_text(
        json.dumps(
            {
                "source": "stackemic-application-runtime",
                "app_name": "shop",
                "startup_attempt_id": startup_attempt,
                "code": "application_runtime_startup_failed",
                "message": "factory failed",
                "recorded_at": 1.0,
                "type": "RuntimeError",
                "cause": _FACTORY_CAUSE,
            }
        ),
        encoding="utf-8",
    )
    error_path.chmod(0o600)

    assert client._read_startup_error(startup_attempt) == {
        "code": "application_runtime_startup_failed",
        "message": "factory failed",
        "recorded_at": 1.0,
        "type": "RuntimeError",
        "cause": _FACTORY_CAUSE,
    }
    assert client._read_startup_error(str(uuid.uuid4())) is None


def test_client_rejects_legacy_startup_error_without_attempt_id(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    use_account_runtime_root(monkeypatch, tmp_path)
    client = ApplicationRuntimeClient(app_name="shop")
    client.home.mkdir(parents=True)
    client.home.chmod(0o700)
    error_path = runtime_paths.startup_error_file(client.home)
    error_path.write_text(
        json.dumps(
            {
                "source": "stackemic-application-runtime",
                "app_name": "shop",
                "message": "old failure",
                "recorded_at": time.time(),
                "type": "RuntimeError",
            }
        ),
        encoding="utf-8",
    )
    error_path.chmod(0o600)

    assert client._read_startup_error(str(uuid.uuid4())) is None


def _write_startup_error(path: Path, startup_attempt: str, message: str) -> None:
    path.write_text(
        json.dumps(
            {
                "source": "stackemic-application-runtime",
                "app_name": "shop",
                "startup_attempt_id": startup_attempt,
                "code": "application_runtime_startup_failed",
                "message": message,
                "recorded_at": 1.0,
                "type": "RuntimeError",
                "cause": {**_FACTORY_CAUSE, "message": message},
            }
        ),
        encoding="utf-8",
    )
    path.chmod(0o600)


def test_client_ignores_startup_error_removed_while_it_is_read(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # A starting runtime removes the stale startup error record while the
    # launcher polls for it; the launcher must keep waiting for readiness.
    use_account_runtime_root(monkeypatch, tmp_path)
    client = ApplicationRuntimeClient(app_name="shop")
    client.home.mkdir(parents=True)
    client.home.chmod(0o700)
    error_path = runtime_paths.startup_error_file(client.home)
    _write_startup_error(error_path, str(uuid.uuid4()), "previous attempt failed")
    real_read = runtime_client_module.read_private_file

    def read_after_removal(path: Path, **kwargs: Any) -> bytes:
        error_path.unlink()
        return real_read(path, **kwargs)

    monkeypatch.setattr(runtime_client_module, "read_private_file", read_after_removal)

    assert client._read_startup_error(str(uuid.uuid4())) is None


def test_client_reads_next_startup_error_after_replacement_while_it_is_read(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    use_account_runtime_root(monkeypatch, tmp_path)
    client = ApplicationRuntimeClient(app_name="shop")
    client.home.mkdir(parents=True)
    client.home.chmod(0o700)
    startup_attempt = str(uuid.uuid4())
    error_path = runtime_paths.startup_error_file(client.home)
    replacement = error_path.with_name("replacement.json")
    _write_startup_error(error_path, str(uuid.uuid4()), "previous attempt failed")
    _write_startup_error(replacement, startup_attempt, "factory failed")
    real_read = runtime_client_module.read_private_file
    replaced: list[bool] = []

    def read_after_replacement(path: Path, **kwargs: Any) -> bytes:
        # The runtime publishes the record with an atomic replace between the
        # reader's identity check and its open.
        if not replaced:
            replaced.append(True)
            os.replace(replacement, error_path)
            raise RuntimeError(
                "The application runtime startup error file changed while it was opened."
            )
        return real_read(path, **kwargs)

    monkeypatch.setattr(runtime_client_module, "read_private_file", read_after_replacement)

    assert client._read_startup_error(startup_attempt) is None
    assert client._read_startup_error(startup_attempt) == {
        "code": "application_runtime_startup_failed",
        "message": "factory failed",
        "recorded_at": 1.0,
        "type": "RuntimeError",
        "cause": _FACTORY_CAUSE,
    }


def test_client_rejects_startup_error_that_stays_unreadable(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    use_account_runtime_root(monkeypatch, tmp_path)
    client = ApplicationRuntimeClient(app_name="shop")
    client.home.mkdir(parents=True)
    client.home.chmod(0o700)
    error_path = runtime_paths.startup_error_file(client.home)
    _write_startup_error(error_path, str(uuid.uuid4()), "previous attempt failed")
    if os.name == "nt":  # Windows has no file mode that makes the record unsafe.
        error_path.write_text("{", encoding="utf-8")
    else:
        error_path.chmod(0o644)

    with pytest.raises(ApplicationRuntimeError, match="startup error is invalid"):
        client._read_startup_error(str(uuid.uuid4()))


def test_candidate_runtime_upgrade_holds_lifecycle_and_maintenance_before_stop(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from stackemic.runtime.application_service import candidate_runtime_upgrade
    from stackemic.runtime.application_service import upgrade as runtime_upgrade

    monkeypatch.chdir(tmp_path)
    use_account_runtime_root(monkeypatch, tmp_path)
    stopped_while_locks_held: list[bool] = []

    def stop(_app_name: str, **_kwargs: object) -> dict[str, object]:
        lifecycle = runtime_paths.lifecycle_lock_file(runtime_paths.runtime_home("shop"))
        assert lifecycle.read_text(encoding="ascii") == str(os.getpid())
        with pytest.raises(MaintenanceLeaseError):
            with maintenance_lease("shop", timeout_seconds=0.0):
                pass
        stopped_while_locks_held.append(True)
        return {"status": "stopped"}

    monkeypatch.setattr(runtime_upgrade, "_stop_application_runtime_coordinated", stop)

    with candidate_runtime_upgrade("shop", timeout_seconds=10.0) as upgrade:
        assert stopped_while_locks_held == [True]
        assert upgrade.maintenance_lease.active is True
        assert upgrade.stop_receipt["status"] == "stopped"
        assert service_main(["--app", "shop", "--startup-attempt", str(uuid.uuid4())]) == 1

    assert upgrade.maintenance_lease.active is False


def test_runtime_stop_holds_lifecycle_lock(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    use_account_runtime_root(monkeypatch, tmp_path)
    home = runtime_paths.runtime_home("shop")

    class AbsentRuntime:
        def observe(self, *, timeout_seconds: float):
            assert timeout_seconds > 0
            assert runtime_paths.lifecycle_lock_file(home).read_text(encoding="ascii") == str(
                os.getpid()
            )
            return SimpleNamespace(status=RuntimeStatus.ABSENT)

    receipt = stop_application_runtime(
        "shop",
        timeout_seconds=10.0,
        client=AbsentRuntime(),
    )

    assert receipt["outcome"] == "absent"


def test_retained_maintenance_lease_cannot_be_released() -> None:
    with maintenance_lease("shop", timeout_seconds=10.0) as lease:
        with lease.retain():
            with pytest.raises(MaintenanceLeaseError, match="in use"):
                lease.release()

        assert lease.active is True


def test_future_runtime_metadata_is_not_available_for_control(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    use_account_runtime_root(monkeypatch, tmp_path)
    client = ApplicationRuntimeClient(app_name="shop")
    client.home.mkdir(parents=True)
    runtime_paths.service_info_file(client.home).write_text(
        json.dumps(
            {
                "source": "stackemic-application-runtime",
                "api_version": 5,
                "app_name": "shop",
                "runtime_identity": {"api_version": 5, "app_name": "shop"},
                "runtime_fingerprint": "future-runtime",
                "artifact_identity": "future-artifact",
                "runtime_id": str(uuid.uuid4()),
                "pid": os.getpid(),
                "process_started_at": time.time(),
                "url": "http://127.0.0.1:23456",
                "token": "a" * 32,
                "schema_attestation": {"verified": True},
            }
        ),
        encoding="utf-8",
    )
    runtime_paths.service_info_file(client.home).chmod(0o600)

    with pytest.raises(ApplicationRuntimeError, match="invalid identity"):
        client._service_info(allow_incompatible=True)


def test_legacy_readiness_is_accepted_only_for_control() -> None:
    client = ApplicationRuntimeClient(app_name="shop")
    payload = {
        "app_name": "shop",
        "runtime_fingerprint": "legacy-runtime",
        "runtime_id": str(uuid.uuid4()),
        "pid": os.getpid(),
        "process_started_at": time.time(),
        "status": "ready",
    }

    assert client._validated_readiness(payload, require_compatible=False) == payload
    with pytest.raises(ApplicationRuntimeError, match="incompatible"):
        client._validated_readiness(payload, require_compatible=True)


def test_startup_deadline_caps_each_runtime_probe(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    use_account_runtime_root(monkeypatch, tmp_path)
    client = ApplicationRuntimeClient(
        app_name="shop",
        startup_timeout_seconds=30,
        request_timeout_seconds=300,
    )
    observed_timeouts: list[float] = []

    def observe(*, timeout_seconds: float):
        observed_timeouts.append(timeout_seconds)
        raise ApplicationRuntimeError("probe blocked")

    monkeypatch.setattr(client, "observe", observe)

    # Test the probe boundary directly. ensure_running() deliberately swallows
    # probe failures and may exhaust its deadline while coordinating under load.
    deadline = time.monotonic() + client.startup_timeout_seconds
    assert client._observation_or_none(deadline) is None

    assert len(observed_timeouts) == 1
    assert 0 < observed_timeouts[0] <= client.startup_timeout_seconds
