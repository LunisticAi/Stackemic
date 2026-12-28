from __future__ import annotations

import json
from pathlib import Path

import pytest

from tools import client_package_inventory


def _write_owner(
    root: Path,
    client_packages: list[str],
    relative_owner: str = "packages/adapters/owner",
) -> Path:
    owner = root / relative_owner
    owner.mkdir(parents=True)
    (owner / "pyproject.toml").write_text(
        f"[tool.stackemic.extension]\nclient-packages = {json.dumps(client_packages)}\n",
        encoding="utf-8",
    )
    return owner


def test_discovery_uses_bounded_owner_roots_only(tmp_path: Path) -> None:
    owner = _write_owner(tmp_path, ["client"])
    package = owner / "client"
    package.mkdir()
    (package / "package.json").write_text(
        json.dumps({"name": "@example/client", "version": "1.0.0"}),
        encoding="utf-8",
    )

    nested = tmp_path / "packages" / "adapters" / "owner" / "node_modules" / "vendored"
    nested.mkdir(parents=True)
    (nested / "pyproject.toml").write_text(
        '[tool.stackemic.extension]\nclient-packages = ["client"]\n',
        encoding="utf-8",
    )
    unlisted = tmp_path / "packages" / "unlisted"
    unlisted.mkdir()
    (unlisted / "pyproject.toml").write_text(
        '[tool.stackemic.extension]\nclient-packages = ["client"]\n',
        encoding="utf-8",
    )
    discovered = client_package_inventory.discover_linked_client_packages(tmp_path)

    assert [(item.name, item.package_root) for item in discovered] == [
        ("@example/client", package.resolve())
    ]


@pytest.mark.parametrize(
    ("client_package", "error"),
    [
        ("/tmp/sibling/client", "must be relative"),
        ("../sibling/client", "escapes its owner"),
    ],
)
def test_discovery_rejects_client_package_outside_owner(
    tmp_path: Path,
    client_package: str,
    error: str,
) -> None:
    _write_owner(tmp_path, [client_package])

    with pytest.raises(ValueError, match=error):
        client_package_inventory.discover_linked_client_packages(tmp_path)
