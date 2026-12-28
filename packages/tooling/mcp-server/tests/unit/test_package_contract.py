from __future__ import annotations

import tomllib
from pathlib import Path

from stackemic.packaging.distributions import release_line_specifier

RELEASE_LINE = release_line_specifier()


def test_package_metadata_and_typed_surface() -> None:
    root = Path(__file__).resolve().parents[2]
    pyproject = tomllib.loads((root / "pyproject.toml").read_text(encoding="utf-8"))

    assert pyproject["project"]["name"] == "stackemic-mcp"
    assert pyproject["project"]["scripts"] == {"stackemic-mcp": "stackemic_mcp.server:main"}
    assert set(pyproject["project"]["dependencies"]) == {
        f"stackemic-core{RELEASE_LINE}",
        f"stackemic-fastmcp{RELEASE_LINE}",
    }
    assert (root / "src/stackemic_mcp/py.typed").is_file()


def test_package_uses_canonical_stackemic_application_layout() -> None:
    root = Path(__file__).resolve().parents[2]
    source = root / "src/stackemic_mcp"

    for relative in (
        "app.py",
        "server.py",
        "runtime.py",
        "domains/__init__.py",
        "domains/project/__init__.py",
        "domains/project/contracts.py",
        "domains/project/stack.py",
        "domains/projects/contracts.py",
        "domains/projects/stack.py",
        "domains/runtime/stack.py",
        "integrations/__init__.py",
        "integrations/analyzer.py",
        "integrations/projects.py",
        "integrations/runtime_control.py",
    ):
        assert (source / relative).is_file(), relative

    assert not (source / "developer.py").exists()
    app_source = (source / "app.py").read_text(encoding="utf-8")
    stack_source = (source / "domains/project/stack.py").read_text(encoding="utf-8")
    server_source = (source / "server.py").read_text(encoding="utf-8")

    assert app_source.count("Stackemic(") == 1
    assert "stacks=APP_STACKS" in app_source
    assert "app.fastmcp.server(" in app_source
    assert 'access="public"' in app_source
    assert "class Project(Stack(BaseModel))" in stack_source
    assert "APP_STACKS = (Project, Projects, Runtime)" in (
        source / "domains/__init__.py"
    ).read_text(encoding="utf-8")
    assert "Stackemic(" not in server_source
    assert "from .app import create_app" in server_source
