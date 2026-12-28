from __future__ import annotations

import tomllib
from pathlib import Path

import stackemic.adapters.swagger as swagger_pkg
from stackemic.adapters.swagger import SwaggerAdapter


def test_swagger_package_exports() -> None:
    package_root = Path(swagger_pkg.__file__).resolve().parent
    assert (package_root / "py.typed").is_file()
    assert SwaggerAdapter.name == "swagger"
    assert SwaggerAdapter.output_kind == "mount"


def test_swagger_adapter_output_kind() -> None:
    assert SwaggerAdapter.output_kind == "mount"


def test_the_package_ships_the_real_swagger_ui_with_its_license() -> None:
    """The page answers 200 also with an empty bundle, so check the bundle itself."""
    assets = Path(swagger_pkg.__file__).resolve().parent / "assets"
    version = (assets / "VERSION").read_text(encoding="utf-8").strip()

    bundle = (assets / "swagger-ui-bundle.js").read_text(encoding="utf-8")
    assert len(bundle) > 1_000_000
    assert version in bundle
    assert (assets / "swagger-ui.css").stat().st_size > 100_000
    assert "Apache License" in (assets / "LICENSE").read_text(encoding="utf-8")
    assert "SmartBear" in (assets / "NOTICE").read_text(encoding="utf-8")
    # The bundle names this file for the licenses of the libraries inside it.
    assert (assets / "swagger-ui-bundle.js.LICENSE.txt").is_file()

    project = tomllib.loads(
        (Path(__file__).resolve().parents[1] / "pyproject.toml").read_text(encoding="utf-8")
    )["project"]
    assert project["license"] == "MPL-2.0 AND Apache-2.0"
    assert {"src/assets/LICENSE", "src/assets/NOTICE"} <= set(project["license-files"])
