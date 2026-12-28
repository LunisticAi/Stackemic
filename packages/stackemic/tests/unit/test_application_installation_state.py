"""The states of an installation change whenever its runtime identity can change."""

from __future__ import annotations

import json
import os
import sys
from importlib import metadata
from pathlib import Path

import pytest
from stackemic.packaging.entry_points import APPLICATIONS_ENTRY_POINT_GROUP
from stackemic.runtime.application_service import artifact as artifact_module
from stackemic.runtime.application_service.file_exports import APPLICATION_EXPORT_VALUE
from stackemic.runtime.application_service.installation_state import (
    MISSING_PATH_STATE,
    application_installation_states,
    path_state,
)


def _install(site: Path, name: str, files: dict[str, str], *, source: Path | None = None) -> Path:
    dist_info = site / f"{name}-1.0.0.dist-info"
    dist_info.mkdir(parents=True)
    contents = {
        f"{dist_info.name}/METADATA": f"Metadata-Version: 2.1\nName: {name}\nVersion: 1.0.0\n",
        f"{dist_info.name}/entry_points.txt": (
            f"[{APPLICATIONS_ENTRY_POINT_GROUP}]\n{name} = {APPLICATION_EXPORT_VALUE}\n"
        ),
        **files,
    }
    if source is not None:
        contents[f"{dist_info.name}/direct_url.json"] = json.dumps(
            {"url": source.as_uri(), "dir_info": {"editable": True}}
        )
    for relative, content in contents.items():
        path = site / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")
    record = "".join(f"{relative},,\n" for relative in (*contents, f"{dist_info.name}/RECORD"))
    (dist_info / "RECORD").write_text(record, encoding="utf-8")
    return dist_info


@pytest.fixture
def site(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    folder = tmp_path / "site-packages"
    folder.mkdir()
    monkeypatch.setattr(sys, "path", [str(folder)])
    monkeypatch.setattr(
        artifact_module.metadata,
        "distributions",
        lambda: tuple(metadata.PathDistribution(item) for item in folder.glob("*.dist-info")),
    )
    monkeypatch.setattr(
        artifact_module,
        "find_app_entry_point",
        lambda name: next(
            entry_point
            for item in folder.glob("*.dist-info")
            for entry_point in metadata.PathDistribution(item).entry_points
            if entry_point.name == name
        ),
    )
    return folder


def test_states_stay_the_same_for_an_unchanged_installation(site: Path) -> None:
    _install(site, "shop", {"shop/app.py": "A = 1\n"})

    states = application_installation_states("shop")

    assert states == application_installation_states("shop")
    assert str(site / "shop" / "app.py") in states
    assert str(site) in states


def test_states_change_with_a_file_a_new_distribution_and_a_removed_file(site: Path) -> None:
    dist_info = _install(site, "shop", {"shop/app.py": "A = 1\n"})
    states = application_installation_states("shop")

    (site / "shop" / "app.py").write_text("A = 22\n", encoding="utf-8")
    edited = application_installation_states("shop")
    assert edited != states

    _install(site, "other", {})
    extended = application_installation_states("shop")
    assert extended[str(site)] != edited[str(site)]

    (site / "shop" / "app.py").unlink()
    assert application_installation_states("shop")[str(site / "shop" / "app.py")] == (
        MISSING_PATH_STATE
    )
    assert str(dist_info / "RECORD") in extended


def test_states_change_with_a_new_file_in_any_folder_of_an_editable_source(
    site: Path, tmp_path: Path
) -> None:
    source = tmp_path / "checkout"
    for folder in ("shop", "shop/orders", ".venv/lib", "shop/__pycache__"):
        (source / folder).mkdir(parents=True)
    (source / "shop" / "app.py").write_text("A = 1\n", encoding="utf-8")
    _install(site, "shop", {}, source=source)
    states = application_installation_states("shop")
    assert str(source / ".venv" / "lib") not in states

    (source / "shop" / "__pycache__" / "app.pyc").write_bytes(b"")
    assert application_installation_states("shop") == states

    (source / "shop" / "orders" / "stack.py").write_text("B = 1\n", encoding="utf-8")
    assert application_installation_states("shop") != states


def test_a_new_hard_link_keeps_the_state(tmp_path: Path) -> None:
    module = tmp_path / "module.py"
    module.write_text("A = 1\n", encoding="utf-8")
    before = path_state(module)

    os.link(module, tmp_path / "linked.py")

    assert path_state(module) == before
