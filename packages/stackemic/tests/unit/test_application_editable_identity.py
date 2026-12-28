"""The identity of an editable application covers what its runtime loads, and nothing else."""

from __future__ import annotations

import json
import os
from importlib import metadata
from pathlib import Path

import pytest
from stackemic.packaging.entry_points import (
    ADAPTER_APPLICATIONS_ENTRY_POINT_GROUP,
    APPLICATIONS_ENTRY_POINT_GROUP,
)
from stackemic.runtime.application_service import artifact as artifact_module
from stackemic.runtime.application_service.artifact import artifact_identity
from stackemic.runtime.application_service.file_exports import APPLICATION_EXPORT_VALUE
from stackemic.runtime.application_service.installation_state import _distribution_paths

needs_symlinks = pytest.mark.skipif(
    os.name == "nt", reason="symlink creation needs a privilege on Windows"
)


def _write(path: Path, content: str = "VALUE = 1\n") -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")
    return path


def _install(
    site: Path,
    project: Path,
    *,
    path_entry: Path | str | None = None,
    mapping: dict[str, Path] | None = None,
    export: str = "shop.app:api",
) -> metadata.PathDistribution:
    """Install ``project`` as an editable application, as a build backend records it."""

    dist_info = site / "shop-1.0.0.dist-info"
    entry_points = f"[{APPLICATIONS_ENTRY_POINT_GROUP}]\nshop = {export}\n"
    if export != APPLICATION_EXPORT_VALUE:
        entry_points += f"[{ADAPTER_APPLICATIONS_ENTRY_POINT_GROUP}]\n4-shop.mcp = shop.mcp:mcp\n"
    contents = {
        f"{dist_info.name}/METADATA": "Metadata-Version: 2.1\nName: shop\nVersion: 1.0.0\n",
        f"{dist_info.name}/entry_points.txt": entry_points,
        f"{dist_info.name}/direct_url.json": json.dumps(
            {"url": project.as_uri(), "dir_info": {"editable": True}}
        ),
    }
    if path_entry is not None:
        contents["_editable_impl_shop.pth"] = f"{path_entry}\n"
    if mapping is not None:
        finder = {name: str(root) for name, root in mapping.items()}
        contents["__editable___shop_1_0_0_finder.py"] = f"MAPPING = {finder!r}\n"
    for relative, content in contents.items():
        _write(site / relative, content)
    record = "".join(f"{relative},,\n" for relative in (*contents, f"{dist_info.name}/RECORD"))
    _write(dist_info / "RECORD", record)
    return metadata.PathDistribution(dist_info)


@pytest.fixture
def project(tmp_path: Path) -> Path:
    root = tmp_path / "project"
    _write(root / "pyproject.toml", "[project]\nname = 'shop'\n")
    for name in ("__init__", "app", "mcp"):
        _write(root / "src" / "shop" / f"{name}.py")
    return root


@pytest.fixture
def distribution(tmp_path: Path, project: Path) -> metadata.PathDistribution:
    return _install(tmp_path / "site", project, path_entry=project / "src")


def _digest(distribution: metadata.PathDistribution) -> str:
    return str(artifact_identity((distribution,))["digest"])


def _source_labels(distribution: metadata.PathDistribution) -> set[str]:
    return {
        label
        for label, _path in artifact_module._immutable_distribution_files(distribution)
        if label.startswith("editable/")
    }


@needs_symlinks
def test_a_symlink_outside_the_import_root_has_no_effect(
    tmp_path: Path, project: Path, distribution: metadata.PathDistribution
) -> None:
    before = _digest(distribution)
    elsewhere = tmp_path / "elsewhere"
    _write(elsewhere / "module.py")
    (project / "trees").mkdir()
    (project / "trees" / "x").symlink_to(elsewhere, target_is_directory=True)
    (project / "linked.py").symlink_to(elsewhere / "module.py")

    assert _digest(distribution) == before


def test_only_the_import_root_changes_the_identity(
    project: Path, distribution: metadata.PathDistribution
) -> None:
    sibling = _write(project / "trees" / "other" / "src" / "shop" / "app.py")
    before = _digest(distribution)

    sibling.write_text("VALUE = 2\n", encoding="utf-8")
    _write(project / ".hypothesis" / "examples" / "1", "state")
    _write(project / "scripts" / "check.py")
    assert _digest(distribution) == before

    _write(project / "src" / "shop" / "app.py", "VALUE = 2\n")
    assert _digest(distribution) != before


@needs_symlinks
def test_a_symlink_in_the_import_root_fails_with_its_path(
    project: Path, distribution: metadata.PathDistribution
) -> None:
    link = project / "src" / "shop" / "linked.py"
    link.symlink_to(project / "src" / "shop" / "app.py")

    with pytest.raises(RuntimeError, match="must not contain symlinks") as failure:
        _digest(distribution)

    assert str(link) in str(failure.value)


@needs_symlinks
@pytest.mark.parametrize("recorded", [True, False])
def test_an_import_root_that_links_outside_the_project_fails_with_its_path(
    tmp_path: Path, project: Path, recorded: bool
) -> None:
    (project / "src").rename(tmp_path / "outside")
    link = project / "src"
    link.symlink_to(tmp_path / "outside", target_is_directory=True)
    distribution = _install(tmp_path / "site", project, path_entry=link if recorded else None)

    with pytest.raises(RuntimeError, match="must not contain symlinks") as failure:
        _digest(distribution)

    assert str(link) in str(failure.value)


def test_the_src_folder_is_the_import_root_without_a_recorded_path(
    tmp_path: Path, project: Path
) -> None:
    _write(project / "trees" / "other.py")

    assert _source_labels(_install(tmp_path / "site", project)) == {
        "editable/src/shop/__init__.py",
        "editable/src/shop/app.py",
        "editable/src/shop/mcp.py",
    }


@needs_symlinks
def test_a_mapped_package_does_not_bring_in_the_project_folder(tmp_path: Path) -> None:
    project = tmp_path / "project"
    package = project / "shop"
    _write(package / "app.py")
    _write(project / "trees" / "other.py")
    (project / "trees" / "x").symlink_to(tmp_path, target_is_directory=True)
    distribution = _install(tmp_path / "site", project, mapping={"shop": package})

    assert _source_labels(distribution) == {"editable/shop/app.py"}


@needs_symlinks
@pytest.mark.parametrize("export", ["shop.app:api", APPLICATION_EXPORT_VALUE])
def test_code_at_the_project_root_keeps_the_whole_folder(tmp_path: Path, export: str) -> None:
    project = tmp_path / "project"
    _write(project / "app.py")
    _write(project / "shop" / "app.py")
    _write(project / "migrations" / "env.py")
    distribution = _install(tmp_path / "site", project, path_entry=project, export=export)

    assert _source_labels(distribution) == {
        "editable/app.py",
        "editable/shop/app.py",
        "editable/migrations/env.py",
    }
    link = project / "shop" / "linked.py"
    link.symlink_to(project / "app.py")
    with pytest.raises(RuntimeError, match="must not contain symlinks") as failure:
        _digest(distribution)
    assert str(link) in str(failure.value)


def test_a_flat_application_beside_a_src_folder_keeps_its_root_modules(
    tmp_path: Path, project: Path
) -> None:
    _write(project / "app.py")
    distribution = _install(tmp_path / "site", project, export=APPLICATION_EXPORT_VALUE)

    assert "editable/app.py" in _source_labels(distribution)


def test_migrations_at_the_project_root_stay_in_the_identity(
    project: Path, distribution: metadata.PathDistribution
) -> None:
    without = artifact_identity((distribution,))
    _write(project / "migrations" / "env.py")
    revision = _write(project / "migrations" / "versions" / "0001_orders.py")
    before = artifact_identity((distribution,))
    assert before["migration_manifest_identity"] != without["migration_manifest_identity"]

    revision.write_text("VALUE = 2\n", encoding="utf-8")
    after = artifact_identity((distribution,))

    assert after["digest"] != before["digest"]
    assert after["migration_manifest_identity"] != before["migration_manifest_identity"]


@pytest.mark.parametrize(
    ("separator", "joined"),
    [
        ("path_separator = newline", "\n    "),
        ("path_separator = os", os.pathsep),
        ("version_path_separator = space", " "),
        ("", ", "),
    ],
)
def test_the_folders_that_alembic_ini_names_stay_in_the_identity(
    tmp_path: Path,
    project: Path,
    distribution: metadata.PathDistribution,
    separator: str,
    joined: str,
) -> None:
    locations = joined.join(
        ("%(here)s/db/versions", "extra/revisions", "stackemic.databases:versions")
    )
    _write(
        project / "alembic.ini",
        f"[alembic]\nscript_location = %(here)s/db\n{separator}\nversion_locations = {locations}\n",
    )
    _write(project / "db" / "env.py")
    _write(project / "db" / "versions" / "0001.py")
    _write(project / "extra" / "revisions" / "0002.py")
    _write(project / "extra" / "notes.py")

    labels = _source_labels(distribution)

    assert labels >= {
        "editable/alembic.ini",
        "editable/db/env.py",
        "editable/db/versions/0001.py",
        "editable/extra/revisions/0002.py",
    }
    assert "editable/extra/notes.py" not in labels


def test_alembic_folders_outside_the_project_belong_to_another_distribution(
    tmp_path: Path, project: Path, distribution: metadata.PathDistribution
) -> None:
    outside = tmp_path / "other" / "versions"
    revision = _write(outside / "0001.py")
    _write(
        project / "alembic.ini",
        "[alembic]\npath_separator = newline\nscript_location = %(here)s/migrations\n"
        f"version_locations =\n    %(here)s/../other/versions\n    {outside}\n",
    )
    before = _digest(distribution)

    revision.write_text("VALUE = 2\n", encoding="utf-8")

    assert _digest(distribution) == before


def test_an_invalid_alembic_ini_does_not_stop_the_identity(
    project: Path, distribution: metadata.PathDistribution
) -> None:
    ini = _write(project / "alembic.ini", "not an ini file\n")
    before = _digest(distribution)

    ini.write_text("[alembic]\nscript_location = %(missing)s/db\n", encoding="utf-8")

    assert _digest(distribution) != before


def test_the_files_that_stackemic_commands_write_stay_out_of_the_identity(
    tmp_path: Path,
) -> None:
    """``stackemic endpoints``, ``freeze``, ``openapi emit`` and ``router build`` write into the
    current folder, which is the import root of an application with its code at the root."""
    project = tmp_path / "project"
    _write(project / "app.py")
    distribution = _install(tmp_path / "site", project, path_entry=project)
    before = _digest(distribution)

    for name in ("ENDPOINTS.md", "openapi.json", "router.cache.json", "stackemic.freeze.json"):
        _write(project / name, "generated")
        assert _digest(distribution) == before, name


@pytest.mark.parametrize(
    ("name", "counts"),
    [
        ("orders.py", True),
        ("settings.toml", True),
        ("settings.json", True),
        (".env", True),
        (".env.local", True),
        ("prompts/system.md", True),
        ("shop/template.html", True),
        ("notes.txt", False),
        ("TODO.md", False),
        ("export.csv", False),
        (".gitignore", False),
        ("server.log", False),
        ("logs/server.log", False),
    ],
)
def test_a_loose_file_beside_root_code_counts_only_as_code_or_settings(
    tmp_path: Path, name: str, counts: bool
) -> None:
    project = tmp_path / "project"
    _write(project / "app.py")
    distribution = _install(tmp_path / "site", project, path_entry=project)
    before = _digest(distribution)

    _write(project / name, "new")

    assert (_digest(distribution) != before) is counts


def test_a_loose_file_in_a_src_import_root_still_counts(
    project: Path, distribution: metadata.PathDistribution
) -> None:
    before = _digest(distribution)
    _write(project / "src" / "words.txt", "new")
    assert _digest(distribution) != before


@needs_symlinks
def test_a_symlink_in_the_migrations_fails_with_its_path(
    project: Path, distribution: metadata.PathDistribution
) -> None:
    link = project / "migrations"
    link.symlink_to(project / "src", target_is_directory=True)

    with pytest.raises(RuntimeError, match="must not contain symlinks") as failure:
        _digest(distribution)

    assert str(link) in str(failure.value)


def test_the_installation_states_follow_the_same_folders(
    project: Path, distribution: metadata.PathDistribution
) -> None:
    _write(project / "trees" / "other" / "app.py")
    orders = _write(project / "src" / "shop" / "orders" / "README.md").parent
    versions = _write(project / "migrations" / "versions" / ".gitkeep", "").parent

    paths = set(_distribution_paths(distribution))

    # The project folder itself shows a new alembic.ini or migrations folder.
    assert {project, project / "src", orders, versions} <= paths
    assert not any(project / "trees" in (path, *path.parents) for path in paths)
