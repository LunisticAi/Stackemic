from __future__ import annotations

import json
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[4]

# Client packages that ship a built `dist` and are consumed through git installs
# until they are published to npm.
INSTALLABLE_CLIENTS = [
    "packages/clients/typescript",
    "packages/adapters/webmcp/client/typescript",
    "packages/clients/plugins/tanstack",
]


@pytest.mark.parametrize("package_root", INSTALLABLE_CLIENTS)
def test_client_builds_dist_on_git_and_file_install(package_root: str) -> None:
    manifest = json.loads((ROOT / package_root / "package.json").read_text(encoding="utf-8"))

    assert "dist" in manifest["files"]
    assert "build" in manifest["scripts"]
    assert manifest["scripts"].get("prepack") == "npm run build", (
        f"{package_root}: git installs ship no dist without a prepack script"
    )
    # `prepare` would also run on `npm ci` of file: consumers and slow hot development.
    assert "prepare" not in manifest["scripts"]


def test_typescript_client_readme_matches_install_contract() -> None:
    readme = (ROOT / "packages/clients/typescript/README.md").read_text(encoding="utf-8")

    assert "runs the package `prepack` script" in readme
    assert "runs the package `prepare` lifecycle" not in readme
