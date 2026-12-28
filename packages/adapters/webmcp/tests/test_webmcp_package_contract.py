from __future__ import annotations

import tomllib
from pathlib import Path

from stackemic.packaging.distributions import release_line_specifier

RELEASE_LINE = release_line_specifier()

PACKAGE_ROOT = Path(__file__).parents[1]


def test_webmcp_package_owns_adapter_and_client_surface_profile() -> None:
    manifest = tomllib.loads((PACKAGE_ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    project = manifest["project"]
    extension = manifest["tool"]["stackemic"]["extension"]

    assert project["name"] == "stackemic-webmcp"
    assert project["dependencies"] == [f"stackemic-core{RELEASE_LINE}"]
    assert extension["python-plugins"] == []
    assert (
        manifest["project"]["entry-points"]["stackemic.adapters"]["webmcp"]
        == "stackemic.adapters.webmcp.adapter:WebMCPAdapter"
    )
    assert extension["profile"] == "client-adapter"
    assert extension["client-packages"] == ["client/typescript"]
    setuptools = manifest["tool"]["setuptools"]
    assert set(setuptools["packages"]) == {"stackemic.adapters.webmcp"}
    assert setuptools["package-dir"] == {"stackemic.adapters.webmcp": "src"}


def test_webmcp_public_root_exports_adapter() -> None:
    from stackemic.adapters.webmcp import WebMCPAdapter

    assert WebMCPAdapter.output_kind == "client"
