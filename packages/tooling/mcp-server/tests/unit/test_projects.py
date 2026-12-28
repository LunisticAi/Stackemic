from __future__ import annotations

from pathlib import Path

import pytest
from stackemic.runtime.application_service.file_exports import APPLICATION_EXPORT_VALUE
from stackemic_mcp.integrations.analyzer import ProjectService
from stackemic_mcp.integrations.projects import ProjectCatalogService


def _project(root: Path, name: str) -> Path:
    root.mkdir(parents=True, exist_ok=True)
    (root / "pyproject.toml").write_text(
        f"[project]\nname = {name!r}\ndependencies = ['stackemic>=0.3']\n",
        encoding="utf-8",
    )
    (root / "app.py").write_text("value = 1\n", encoding="utf-8")
    return root


def test_catalog_discovers_primary_and_projects_from_multiple_allowed_roots(tmp_path: Path) -> None:
    primary = _project(tmp_path / "primary", "primary")
    other = _project(tmp_path / "other", "other")
    service = ProjectCatalogService(primary, [tmp_path / "other"])

    result = service.list_projects()

    assert result["allowed_roots"] == [str(primary.resolve()), str((tmp_path / "other").resolve())]
    assert [item["name"] for item in result["items"]] == ["other", "primary"]
    assert sum(item["primary"] for item in result["items"]) == 1
    assert result["items"][0]["root"] == str(other.resolve())


def test_catalog_defaults_to_primary_and_deduplicates_roots(tmp_path: Path) -> None:
    primary = _project(tmp_path / "primary", "primary")
    service = ProjectCatalogService(primary, [primary, primary])

    result = service.list_projects()

    assert result["allowed_roots"] == [str(primary.resolve())]
    assert len(result["items"]) == 1


def test_catalog_rejects_invalid_or_symlink_configured_roots(tmp_path: Path) -> None:
    primary = _project(tmp_path / "primary", "primary")
    with pytest.raises(ValueError, match="directory"):
        ProjectCatalogService(primary, [tmp_path / "missing"])
    linked = tmp_path / "linked"
    linked.symlink_to(primary, target_is_directory=True)
    with pytest.raises(ValueError, match="symlink"):
        ProjectCatalogService(primary, [linked])


def test_catalog_excludes_trees_caches_and_outside_roots(tmp_path: Path) -> None:
    primary = _project(tmp_path / "primary", "primary")
    _project(primary / "trees" / "ignored", "ignored-tree")
    _project(primary / ".pytest_cache" / "ignored", "ignored-cache")
    _project(tmp_path / "outside", "outside")

    result = ProjectCatalogService(primary).list_projects()

    assert [item["name"] for item in result["items"]] == ["primary"]


def test_catalog_excludes_unrelated_and_malformed_projects(tmp_path: Path) -> None:
    primary = _project(tmp_path / "primary", "primary")
    unrelated = tmp_path / "unrelated"
    unrelated.mkdir()
    (unrelated / "pyproject.toml").write_text(
        "[project]\nname = 'unrelated'\ndependencies = ['httpx']\n", encoding="utf-8"
    )
    malformed = tmp_path / "malformed"
    malformed.mkdir()
    (malformed / "pyproject.toml").write_text("not = [valid", encoding="utf-8")

    result = ProjectCatalogService(primary, [unrelated, malformed]).list_projects()

    assert [item["name"] for item in result["items"]] == ["primary"]


def test_catalog_does_not_read_symlinked_primary_manifest(tmp_path: Path) -> None:
    primary = tmp_path / "primary"
    primary.mkdir()
    outside = _project(tmp_path / "outside", "outside-secret") / "pyproject.toml"
    (primary / "pyproject.toml").symlink_to(outside)

    result = ProjectCatalogService(primary).list_projects()

    assert [item["name"] for item in result["items"]] == ["primary"]


def test_catalog_ids_and_order_are_stable_and_paged(tmp_path: Path) -> None:
    primary = _project(tmp_path / "primary", "primary")
    _project(tmp_path / "z", "zulu")
    _project(tmp_path / "a", "alpha")
    service = ProjectCatalogService(primary, [tmp_path / "z", tmp_path / "a"])

    first = service.list_projects(page=1, per_page=2)
    second = service.list_projects(page=2, per_page=2)
    repeat = service.list_projects(query="ALP")

    assert [item["name"] for item in first["items"]] == ["alpha", "primary"]
    assert [item["name"] for item in second["items"]] == ["zulu"]
    assert first["pagination"] == {
        "total": 3,
        "page": 1,
        "per_page": 2,
        "pages": 2,
        "has_next": True,
        "has_previous": False,
    }
    assert repeat["items"][0]["name"] == "alpha"
    assert repeat["items"][0]["project_id"] == service.list_projects()["items"][0]["project_id"]


def test_catalog_lookup_and_selected_project_confine_paths(tmp_path: Path) -> None:
    primary = _project(tmp_path / "primary", "primary")
    service = ProjectCatalogService(primary)
    project_id = service.list_projects()["items"][0]["project_id"]

    assert service.get_project(project_id)["project_id"] == project_id
    with pytest.raises(ValueError, match="unknown project"):
        service.get_project("unknown")
    with pytest.raises(ValueError, match="inside the configured project root"):
        service.analyzer(project_id).inspect(paths=["../outside.py"])


def test_catalog_analysis_selects_any_project_without_mutating_current_project(
    tmp_path: Path,
) -> None:
    primary = _project(tmp_path / "primary", "primary")
    other = _project(tmp_path / "other", "other")
    service = ProjectCatalogService(primary, [other])
    other_id = next(
        item["project_id"]
        for item in service.list_projects()["items"]
        if item["root"] == str(other.resolve())
    )

    result = service.analyzer(other_id).inspect(paths=["app.py"])

    assert result["project"]["root"] == str(other.resolve())
    assert result["project"]["name"] == "other"
    assert result["project"]["project_id"] == other_id
    assert service.selected_project()["root"] == str(primary.resolve())


def test_catalog_caches_one_analyzer_per_project(tmp_path: Path) -> None:
    primary = _project(tmp_path / "primary", "primary")
    other = _project(tmp_path / "other", "other")
    service = ProjectCatalogService(primary, [other])
    first = service.list_projects()["items"]
    project_id = next(item["project_id"] for item in first if item["name"] == "other")
    assert service.analyzer(project_id) is service.analyzer(project_id)
    assert service.analyzer() is service.analyzer()


def test_catalog_refreshes_cached_analyzer_when_project_name_changes(tmp_path: Path) -> None:
    primary = _project(tmp_path / "primary", "before")
    service = ProjectCatalogService(primary)
    first = service.analyzer()

    (primary / "pyproject.toml").write_text(
        "[project]\nname = 'after'\ndependencies = ['stackemic>=0.3']\n",
        encoding="utf-8",
    )
    second = service.analyzer()

    assert second is not first
    assert second.inspect(paths=["app.py"])["project"]["name"] == "after"


def test_catalog_discovers_workspace_application_entry_points(tmp_path: Path) -> None:
    primary = _project(tmp_path / "primary", "primary")
    (primary / "pyproject.toml").write_text(
        f"""[project]
name = "primary"
dependencies = ["stackemic>=0.3"]

[project.entry-points."stackemic.apps"]
primary = "{APPLICATION_EXPORT_VALUE}"
""",
        encoding="utf-8",
    )
    other = _project(tmp_path / "other", "other")
    (other / "pyproject.toml").write_text(
        f"""[project]
name = "other"
dependencies = ["stackemic>=0.3"]

[project.entry-points."stackemic.apps"]
worker = "{APPLICATION_EXPORT_VALUE}"
""",
        encoding="utf-8",
    )

    apps = ProjectCatalogService(primary, [other]).application_entry_points()

    assert apps == (
        {
            "app_name": "worker",
            "entry_point": APPLICATION_EXPORT_VALUE,
            "project_id": ProjectCatalogService(other).list_projects()["items"][0]["project_id"],
            "project_root": str(other.resolve()),
        },
        {
            "app_name": "primary",
            "entry_point": APPLICATION_EXPORT_VALUE,
            "project_id": ProjectCatalogService(primary).list_projects()["items"][0]["project_id"],
            "project_root": str(primary.resolve()),
        },
    )


def test_catalog_ignores_direct_module_application_entry_points(tmp_path: Path) -> None:
    primary = _project(tmp_path / "primary", "primary")
    (primary / "pyproject.toml").write_text(
        f"""[project]
name = "primary"
dependencies = ["stackemic>=0.3"]

[project.entry-points."stackemic.apps"]
legacy = "primary.app:create_app"
wrapper = "primary_app.module:app"
canonical = "{APPLICATION_EXPORT_VALUE}"
""",
        encoding="utf-8",
    )

    apps = ProjectCatalogService(primary).application_entry_points()

    assert apps == (
        {
            "app_name": "canonical",
            "entry_point": APPLICATION_EXPORT_VALUE,
            "project_id": ProjectCatalogService(primary).list_projects()["items"][0]["project_id"],
            "project_root": str(primary.resolve()),
        },
    )


def test_catalog_ignores_invalid_workspace_application_entry_points(tmp_path: Path) -> None:
    primary = _project(tmp_path / "primary", "primary")
    (primary / "pyproject.toml").write_text(
        """[project]
name = "primary"
dependencies = ["stackemic>=0.3"]

[project.entry-points."stackemic.apps"]
blank = ""
invalid = 42
""",
        encoding="utf-8",
    )

    assert ProjectCatalogService(primary).application_entry_points() == ()


def test_projects_stack_exposes_route_only_tools() -> None:
    import inspect

    from stackemic_mcp.domains.projects.stack import Projects

    source = inspect.getsource(Projects)
    assert Projects.__route__ == "projects"
    assert 'GET("list"' in source
    assert 'GET("get"' in source
    assert 'POST("inspect"' not in source
    assert 'POST("validate"' not in source


def test_hidden_folders_and_virtual_environments_hold_no_projects(tmp_path: Path) -> None:
    primary = _project(tmp_path / "primary", "primary")
    _project(primary / "apps" / "shop", "shop")
    _project(primary / ".tool" / ".data" / "copy", "copy")
    environment = _project(primary / "env", "environment")
    (environment / "pyvenv.cfg").write_text("home = /usr/bin\n", encoding="utf-8")

    result = ProjectCatalogService(primary).list_projects()

    assert [item["name"] for item in result["items"]] == ["primary", "shop"]
    files = result_files(primary)
    assert files == ["app.py", "apps/shop/app.py"]


def result_files(root: Path) -> list[str]:
    return [
        path.relative_to(root.resolve()).as_posix()
        for path in ProjectService(root)._resolve_files(None)
    ]


def test_a_project_inside_a_hidden_folder_is_still_readable(tmp_path: Path) -> None:
    """Only folders below the root are skipped, so a hidden parent does not matter."""
    root = _project(tmp_path / ".checkouts" / "shop", "shop")

    assert result_files(root) == ["app.py"]
