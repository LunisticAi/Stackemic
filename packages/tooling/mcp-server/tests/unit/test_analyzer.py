from __future__ import annotations

import os
from dataclasses import replace
from pathlib import Path

import pytest
from stackemic_mcp.integrations.analyzer import ProjectService


def _write_app(path: Path, *, valid: bool = True) -> Path:
    self_parameter = "self" if valid else ""
    path.write_text(
        (
            "from stackemic import BaseModel, GET, Stack\n\n"
            "class User(Stack(BaseModel)):\n"
            "    @GET\n"
            f"    def list({self_parameter}) -> list[object]:\n"
            "        return []\n"
        ),
        encoding="utf-8",
    )
    return path


@pytest.mark.skipif(not hasattr(os, "geteuid") or os.geteuid() == 0, reason="needs file modes")
def test_a_file_without_readable_text_is_named_and_left_out(tmp_path: Path) -> None:
    _write_app(tmp_path / "app.py")
    locked = tmp_path / "locked.py"
    locked.write_text("x = 1\n")
    locked.chmod(0)
    (tmp_path / "broken.py").write_bytes(b"name = '\xe9'\n")
    (tmp_path / "latin.py").write_bytes(b"# -*- coding: latin-1 -*-\nname = '\xe9'\n")

    result = ProjectService(tmp_path).validate()

    named = {
        item["path"]: item["severity"]
        for item in result["diagnostics"]
        if item["code"] == "STACKEMIC_MCP_SOURCE_UNREADABLE"
    }
    assert named == {"locked.py": "warning", "broken.py": "error"}


@pytest.mark.parametrize(
    "content",
    [
        b"name = '\xe9'\n",
        b"x=1\0\n",
        b"# coding: nope\n",
        b"# coding: rot13\nx=1\n",
        b"# coding: undefined\nx=1\n",
    ],
    ids=["bytes", "null", "unknown", "rot13", "undefined"],
)
def test_a_file_that_python_cannot_read_makes_the_project_invalid(
    tmp_path: Path, content: bytes
) -> None:
    _write_app(tmp_path / "app.py")
    (tmp_path / "broken.py").write_bytes(content)

    result = ProjectService(tmp_path).validate()

    assert result["valid"] is False
    assert {item["path"] for item in result["diagnostics"] if item["severity"] == "error"} == {
        "broken.py"
    }


def test_project_inspection_returns_stable_structured_graph(tmp_path: Path) -> None:
    app_path = _write_app(tmp_path / "app.py")
    service = ProjectService(tmp_path)

    result = service.inspect(paths=["app.py"])

    assert result["ok"] is True
    assert result["project"]["root"] == str(tmp_path.resolve())
    assert result["project"]["revision"].startswith("sha256:")
    assert result["summary"] == {
        "applications": 1,
        "diagnostics": 0,
        "endpoints": 1,
        "errors": 0,
        "files": 1,
        "models": 1,
        "plugins": 0,
        "stacks": 1,
        "warnings": 0,
    }
    assert result["graph"]["models"][0]["name"] == "User"
    assert result["graph"]["endpoints"][0]["id"] == "User.list"
    assert result["evidence"] == [
        {
            "path": app_path.relative_to(tmp_path).as_posix(),
            "symbol": "User.list",
            "line": 5,
        }
    ]


def test_project_validation_returns_analyzer_diagnostics(tmp_path: Path) -> None:
    _write_app(tmp_path / "invalid.py", valid=False)
    service = ProjectService(tmp_path)

    result = service.validate(paths=["invalid.py"])

    assert result["ok"] is False
    assert result["valid"] is False
    assert any(
        diagnostic["code"] == "STACKEMIC_ENDPOINT_SELF_REQUIRED"
        for diagnostic in result["diagnostics"]
    )
    diagnostic = next(
        item for item in result["diagnostics"] if item["code"] == "STACKEMIC_ENDPOINT_SELF_REQUIRED"
    )
    assert diagnostic["path"] == "invalid.py"
    assert diagnostic["severity"] == "error"


def test_project_service_rejects_paths_outside_fixed_root(tmp_path: Path) -> None:
    outside = tmp_path.parent / "outside.py"
    outside.write_text("value = 1\n", encoding="utf-8")
    service = ProjectService(tmp_path)

    with pytest.raises(ValueError, match="must stay inside the configured project root"):
        service.inspect(paths=["../outside.py"])


def test_project_service_rejects_symlink_escape(tmp_path: Path) -> None:
    outside = tmp_path.parent / "outside-symlink.py"
    outside.write_text("value = 1\n", encoding="utf-8")
    (tmp_path / "linked.py").symlink_to(outside)
    service = ProjectService(tmp_path)

    with pytest.raises(ValueError, match="must stay inside the configured project root"):
        service.inspect(paths=["linked.py"])


def test_complete_discovery_skips_symlink_escape(tmp_path: Path) -> None:
    stable = _write_app(tmp_path / "stable.py")
    outside = tmp_path.parent / "outside-discovery.py"
    _write_app(outside)
    (tmp_path / "linked.py").symlink_to(outside)

    result = ProjectService(tmp_path).inspect()

    assert result["summary"]["files"] == 1
    assert result["graph"]["models"][0]["path"] == stable.name


def test_default_discovery_excludes_nested_worktrees_and_virtualenvs(tmp_path: Path) -> None:
    _write_app(tmp_path / "app.py")
    for excluded in (".venv", "trees"):
        directory = tmp_path / excluded
        directory.mkdir()
        _write_app(directory / "ignored.py")
    service = ProjectService(tmp_path)

    result = service.inspect()

    assert result["summary"]["files"] == 1
    assert [item["path"] for item in result["graph"]["models"]] == ["app.py"]


def test_endpoint_explanation_uses_same_project_snapshot(
    tmp_path: Path,
) -> None:
    _write_app(tmp_path / "app.py")
    service = ProjectService(tmp_path)

    endpoint = service.explain_endpoint("User.list", paths=["app.py"])

    assert endpoint["ok"] is True
    assert endpoint["endpoint"]["id"] == "User.list"
    assert endpoint["endpoint"]["owner"] == "User"
    assert endpoint["endpoint"]["method"] == "list"


def _graph_with_canonical_ids(service: ProjectService, *owners: tuple[str, str]) -> None:
    """Give the endpoints the canonical IDs that a loaded app graph has."""
    endpoints = [
        {
            "id": f"stack_1:{module}.{owner}:list:GET:/api",
            "owner": owner,
            "method": "list",
            "path": "app.py",
        }
        for module, owner in owners
    ]
    evidence = tuple({"path": "app.py", "symbol": item["id"], "line": 5} for item in endpoints)
    snapshot = service._snapshot(["app.py"])
    replaced = replace(
        snapshot, graph={**snapshot.graph, "endpoints": endpoints}, evidence=evidence
    )
    service._snapshot = lambda paths=None, *, revision=None: replaced  # type: ignore[method-assign]


def test_endpoint_with_a_canonical_id_is_found_by_owner_and_method(tmp_path: Path) -> None:
    _write_app(tmp_path / "app.py")
    service = ProjectService(tmp_path)
    _graph_with_canonical_ids(service, ("app", "User"))

    by_name = service.explain_endpoint("User.list")
    by_id = service.explain_endpoint("stack_1:app.User:list:GET:/api")

    assert by_name["ok"] is True
    assert by_name["endpoint"] == by_id["endpoint"]
    assert by_name["evidence"] == by_id["evidence"] != []


def test_owner_and_method_that_name_two_endpoints_return_both_ids(tmp_path: Path) -> None:
    _write_app(tmp_path / "app.py")
    service = ProjectService(tmp_path)
    _graph_with_canonical_ids(service, ("sales", "User"), ("support", "User"))

    result = service.explain_endpoint("User.list")

    assert result["ok"] is False
    diagnostic = result["diagnostics"][0]
    assert diagnostic["code"] == "STACKEMIC_MCP_ENDPOINT_AMBIGUOUS"
    assert "stack_1:sales.User:list:GET:/api" in diagnostic["message"]
    assert "stack_1:support.User:list:GET:/api" in diagnostic["message"]


def test_project_service_has_no_method_state_explanation_surface(tmp_path: Path) -> None:
    service = ProjectService(tmp_path)

    assert not hasattr(service, "explain_method_state")


def test_unknown_endpoint_returns_structured_failure(tmp_path: Path) -> None:
    _write_app(tmp_path / "app.py")
    service = ProjectService(tmp_path)

    result = service.explain_endpoint("Missing.get", paths=["app.py"])

    assert result["ok"] is False
    assert result["diagnostics"] == [
        {
            "code": "STACKEMIC_MCP_ENDPOINT_NOT_FOUND",
            "message": "Endpoint 'Missing.get' was not found in the project graph.",
            "path": None,
            "quick_fix": None,
            "range": None,
            "severity": "error",
            "source": "stackemic-mcp",
        }
    ]


def test_graph_page_paginates_with_stable_order_and_bounds(tmp_path: Path) -> None:
    _write_app(tmp_path / "z.py")
    _write_app(tmp_path / "a.py")
    service = ProjectService(tmp_path)

    first = service.graph_page("models", page=1, per_page=1)
    second = service.graph_page("models", page=2, per_page=1)

    assert [item["path"] for item in first["items"]] == ["a.py"]
    assert [item["path"] for item in second["items"]] == ["z.py"]
    assert first["pagination"] == {
        "total": 2,
        "page": 1,
        "per_page": 1,
        "pages": 2,
        "has_next": True,
        "has_previous": False,
    }
    with pytest.raises(ValueError, match="per_page"):
        service.graph_page("models", per_page=101)
    with pytest.raises(ValueError, match="page"):
        service.graph_page("models", page=0)


def test_graph_search_and_filters_are_deterministic(tmp_path: Path) -> None:
    (tmp_path / "src").mkdir()
    _write_app(tmp_path / "src" / "user.py")
    _write_app(tmp_path / "other.py")
    service = ProjectService(tmp_path)

    result = service.graph_search("User", kinds=["models"], path_prefix="src/")
    first = service.graph_search("User", kinds=["models"], page=1, per_page=1)
    second = service.graph_search("User", kinds=["models"], page=2, per_page=1)

    assert [item["path"] for item in result["items"]] == ["src/user.py"]
    assert result["query"] == "User"
    assert [item["path"] for item in first["items"]] == ["other.py"]
    assert [item["path"] for item in second["items"]] == ["src/user.py"]
    assert first["pagination"] == {
        "total": 2,
        "page": 1,
        "per_page": 1,
        "pages": 2,
        "has_next": True,
        "has_previous": False,
    }
    with pytest.raises(ValueError, match="unknown graph kind"):
        service.graph_page("unknown")


def test_graph_revision_item_and_manifest(tmp_path: Path) -> None:
    _write_app(tmp_path / "app.py")
    service = ProjectService(tmp_path)

    manifest = service.graph_manifest(paths=["app.py"])
    revision = manifest["project"]["revision"]
    item = service.graph_item("endpoints", "User.list", revision=revision, paths=["app.py"])

    assert manifest["available_kinds"] == [
        "applications",
        "models",
        "endpoints",
        "stacks",
        "plugins",
        "diagnostics",
        "evidence",
    ]
    assert manifest["counts"]["endpoints"] == 1
    assert item["item"]["id"] == "User.list"
    assert item["evidence"]
    missing = service.graph_item("endpoints", "Missing.get", revision=revision, paths=["app.py"])
    assert missing["ok"] is False
    assert missing["item"] is None
    assert missing["evidence"] == []
    assert missing["diagnostics"][0]["code"] == "STACKEMIC_MCP_GRAPH_ITEM_NOT_FOUND"
    with pytest.raises(ValueError, match="stale revision"):
        service.graph_page("models", revision="sha256:stale", paths=["app.py"])


def test_snapshot_cache_reuses_revision_and_invalidates_changed_files(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    app_path = _write_app(tmp_path / "app.py")
    service = ProjectService(tmp_path)
    calls = 0
    original = service._analyzer.analyze_files

    def counted(files: object, **kwargs: object) -> object:
        nonlocal calls
        calls += 1
        return original(files, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(service._analyzer, "analyze_files", counted)
    service.graph_page("models", paths=["app.py"])
    service.graph_page("models", paths=["app.py"])
    app_path.write_text(app_path.read_text(encoding="utf-8") + "\n", encoding="utf-8")
    service.graph_page("models", paths=["app.py"])

    assert calls == 2


def test_complete_discovery_retries_when_source_disappears_during_snapshot(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    stable = _write_app(tmp_path / "stable.py")
    transient = _write_app(tmp_path / "transient.py")
    original = Path.read_bytes

    def disappearing(path: Path) -> bytes:
        if path == transient and transient.exists():
            transient.unlink()
            raise FileNotFoundError(transient)
        return original(path)

    monkeypatch.setattr(Path, "read_bytes", disappearing)

    result = ProjectService(tmp_path).inspect()

    assert result["summary"]["files"] == 1
    assert result["graph"]["models"][0]["path"] == stable.name


def test_explicit_source_disappearance_is_a_validation_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    transient = _write_app(tmp_path / "transient.py")
    original = Path.read_bytes

    def disappearing(path: Path) -> bytes:
        if path == transient and transient.exists():
            transient.unlink()
            raise FileNotFoundError(transient)
        return original(path)

    monkeypatch.setattr(Path, "read_bytes", disappearing)

    with pytest.raises(ValueError, match="changed during analysis"):
        ProjectService(tmp_path).inspect(paths=["transient.py"])
