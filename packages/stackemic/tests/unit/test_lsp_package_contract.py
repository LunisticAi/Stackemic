from __future__ import annotations

import tomllib
from pathlib import Path

import pytest
from stackemic.packaging.distributions import release_line_specifier

RELEASE_LINE = release_line_specifier()


def test_lsp_python_package_contract() -> None:
    pytest.importorskip("lsprotocol")
    pytest.importorskip("pygls")

    import stackemic_lsp.features.inlay_hints  # noqa: F401
    import stackemic_lsp.features.semantic_tokens  # noqa: F401

    root = Path(__file__).resolve().parents[4]
    pyproject = tomllib.loads(
        (root / "packages" / "tooling" / "language-server" / "pyproject.toml").read_text(
            encoding="utf-8"
        )
    )
    project = pyproject["project"]
    assert project["name"] == "stackemic-lsp"
    assert project["requires-python"] == ">=3.11"
    assert project["dependencies"] == [
        f"stackemic-core{RELEASE_LINE}",
        "pygls>=2.1.1,<3",
        "lsprotocol>=2025.0.0,<2027",
    ]
    scripts = pyproject["project"]["scripts"]
    assert scripts["stackemic-lsp"] == "stackemic_lsp.server:main"
