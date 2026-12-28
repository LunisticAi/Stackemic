"""Participant selection cost of the installed artifact identity.

The cost of the identity follows the participating distributions, not the size of the
environment: the files of a distribution that does not take part are never listed or
checked, and the metadata of each installed distribution is parsed once.
"""

from __future__ import annotations

import os
from importlib import metadata
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from stackemic.packaging.entry_points import (
    APPLICATIONS_ENTRY_POINT_GROUP,
    PLUGINS_ENTRY_POINT_GROUP,
)
from stackemic.runtime.application_service import artifact as artifact_module
from stackemic.runtime.application_service.file_exports import APPLICATION_EXPORT_VALUE

# Captured from the selection that listed every file of every installed distribution.
# The same installation must keep the same identity, so that a runtime that already
# runs does not report an identity mismatch.
_FIXTURE_ENVIRONMENT_DIGEST = "05da7bb1eba57a059920faa40c2ad9f9c85dc517582b135b6f248d35dc285f4b"


class _CountingDistribution(metadata.PathDistribution):
    """An installed distribution that counts reads of its file list and its metadata."""

    def __init__(self, path: Path) -> None:
        super().__init__(path)
        self.files_reads = 0
        self.metadata_reads = 0

    @property
    def files(self) -> Any:  # type: ignore[override]
        self.files_reads += 1
        return super().files

    @property
    def metadata(self) -> Any:  # type: ignore[override]
        self.metadata_reads += 1
        return super().metadata


def _install(
    site: Path,
    name: str,
    files: dict[str, str],
    *,
    version: str = "1.0.0",
    entry_points: str = "",
    requires: tuple[str, ...] = (),
    missing: tuple[str, ...] = (),
) -> _CountingDistribution:
    """Install a wheel-shaped distribution: its files, METADATA, RECORD and entry points."""

    dist_info = site / f"{name.replace('-', '_')}-{version}.dist-info"
    dist_info.mkdir(parents=True)
    lines = ["Metadata-Version: 2.1", f"Name: {name}", f"Version: {version}"]
    lines.extend(f"Requires-Dist: {requirement}" for requirement in requires)
    (dist_info / "METADATA").write_text("\n".join(lines) + "\n", encoding="utf-8")
    recorded = []
    for relative, content in files.items():
        path = site / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")
        recorded.append(relative)
    recorded.extend(missing)
    if entry_points:
        (dist_info / "entry_points.txt").write_text(entry_points, encoding="utf-8")
        recorded.append(f"{dist_info.name}/entry_points.txt")
    recorded.extend((f"{dist_info.name}/METADATA", f"{dist_info.name}/RECORD"))
    record = "".join(f"{relative},,\n" for relative in recorded)
    (dist_info / "RECORD").write_text(record, encoding="utf-8")
    return _CountingDistribution(dist_info)


def _heavy(site: Path, name: str = "heavy", count: int = 400) -> _CountingDistribution:
    module = name.replace("-", "_")
    return _install(site, name, {f"{module}/part_{index}.py": "" for index in range(count)})


def _environment(
    monkeypatch: pytest.MonkeyPatch,
    distributions: tuple[Any, ...],
    *,
    app: Any | None = None,
) -> None:
    def find_app(_app_name: str) -> object:
        if app is None:
            raise artifact_module.InstalledAppNotFound("missing")
        return SimpleNamespace(dist=app)

    monkeypatch.setattr(artifact_module.metadata, "distributions", lambda: distributions)
    monkeypatch.setattr(artifact_module, "find_app_entry_point", find_app)


@pytest.fixture
def stat_paths(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Record the path of every ``os.stat`` and ``os.lstat`` call."""

    paths: list[str] = []
    real_stat, real_lstat = os.stat, os.lstat

    def counting_stat(path: Any, *args: Any, **kwargs: Any) -> os.stat_result:
        paths.append(str(path))
        return real_stat(path, *args, **kwargs)

    def counting_lstat(path: Any, *args: Any, **kwargs: Any) -> os.stat_result:
        paths.append(str(path))
        return real_lstat(path, *args, **kwargs)

    monkeypatch.setattr(os, "stat", counting_stat)
    monkeypatch.setattr(os, "lstat", counting_lstat)
    return paths


def _fixture_environment(site: Path) -> dict[str, _CountingDistribution]:
    return {
        "shop": _install(
            site,
            "shop",
            {"shop/__init__.py": "", "shop/stack.py": "ENDPOINT = 'orders'\n"},
            entry_points=f"[{APPLICATIONS_ENTRY_POINT_GROUP}]\nshop = {APPLICATION_EXPORT_VALUE}\n",
            requires=("shop-helpers>=1",),
        ),
        "stackemic-audit": _install(
            site,
            "stackemic-audit",
            {"stackemic_audit/__init__.py": "", "stackemic_audit/plugin.py": "class Plugin: ...\n"},
            entry_points=f"[{PLUGINS_ENTRY_POINT_GROUP}]\naudit = stackemic_audit.plugin:Plugin\n",
        ),
        "stackemic-timestamps": _install(
            site,
            "stackemic-timestamps",
            {"stackemic/timestamps/__init__.py": "STAMP = 1\n"},
        ),
        "shop-helpers": _install(site, "shop-helpers", {"shop_helpers/__init__.py": "X = 1\n"}),
        "heavy": _heavy(site),
    }


def test_selection_never_lists_or_checks_the_files_of_unrelated_distributions(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    stat_paths: list[str],
) -> None:
    site = tmp_path / "site-packages"
    owner = _install(site, "stackemic-audit", {"stackemic/audit.py": "OWNER = 'audit'\n"})
    heavy = _heavy(site)
    _environment(monkeypatch, (owner, heavy))
    stat_paths.clear()

    selected = artifact_module._participating_distributions("missing")

    heavy_root = str(site / "heavy")
    assert selected == (owner,)
    assert heavy.files_reads == 0
    assert [path for path in stat_paths if path.startswith(heavy_root)] == []


def test_selection_parses_the_metadata_of_each_unrelated_distribution_once(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    site = tmp_path / "site-packages"
    installed = _fixture_environment(site)
    unrelated = [_heavy(site, f"unrelated-{index}", count=2) for index in range(10)]
    app = installed["shop"]
    _environment(monkeypatch, (*installed.values(), *unrelated), app=app)

    artifact_module._participating_distributions("shop")

    assert [distribution.metadata_reads for distribution in unrelated] == [1] * len(unrelated)
    assert installed["heavy"].metadata_reads == 1


def test_identity_lists_the_files_of_each_participant_once(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    site = tmp_path / "site-packages"
    installed = _fixture_environment(site)
    _environment(monkeypatch, tuple(installed.values()), app=installed["shop"])

    identity = artifact_module.application_artifact_identity("shop")

    participants = {"shop", "stackemic-audit", "stackemic-timestamps"}
    assert {record["name"] for record in identity["distributions"]} == participants
    assert {name: item.files_reads for name, item in installed.items()} == {
        "shop": 1,
        "stackemic-audit": 1,
        "stackemic-timestamps": 1,
        "shop-helpers": 0,
        "heavy": 0,
    }


def test_identity_of_an_unchanged_installation_keeps_its_digest(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    site = tmp_path / "site-packages"
    installed = _fixture_environment(site)
    _environment(monkeypatch, tuple(installed.values()), app=installed["shop"])

    identity = artifact_module.application_artifact_identity("shop")

    assert identity["digest"] == _FIXTURE_ENVIRONMENT_DIGEST


def test_selection_ignores_a_distribution_shadowed_by_an_earlier_one_of_the_same_name(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A name resolves to its first distribution, as in `importlib.metadata`.

    A stale `shop.egg-info` in a source folder that is later on `sys.path` has the
    same name and entry points as the installed `shop`. The selection and the
    identity use the installed one and do not report a name collision.
    """

    entry_points = (
        f"[{APPLICATIONS_ENTRY_POINT_GROUP}]\nshop = {APPLICATION_EXPORT_VALUE}\n"
        f"[{PLUGINS_ENTRY_POINT_GROUP}]\naudit = shop.plugin:Plugin\n"
    )
    installed = _install(
        tmp_path / "site-packages",
        "shop",
        {"shop/__init__.py": "", "shop/plugin.py": "class Plugin: ...\n"},
        entry_points=entry_points,
    )
    stale = tmp_path / "src" / "shop.egg-info"
    stale.mkdir(parents=True)
    (stale / "PKG-INFO").write_text(
        "Metadata-Version: 2.1\nName: shop\nVersion: 1.0.0\n", encoding="utf-8"
    )
    (stale / "entry_points.txt").write_text(entry_points, encoding="utf-8")
    (stale / "SOURCES.txt").write_text("shop/__init__.py\nshop/plugin.py\n", encoding="utf-8")
    _environment(monkeypatch, (installed, _CountingDistribution(stale)), app=installed)

    assert artifact_module._participating_distributions("shop") == (installed,)
    assert artifact_module.application_artifact_identity(
        "shop"
    ) == artifact_module.artifact_identity((installed,))


def test_namespace_owner_found_only_through_its_record(tmp_path: Path) -> None:
    site = tmp_path / "site-packages"
    owner = _install(site, "stackemic-webmcp", {"stackemic/webmcp/__init__.py": ""})

    assert artifact_module._extension_entry_point_modules(owner) == ()
    assert artifact_module._distribution_owns_namespace(owner, "stackemic") is True
    assert owner.files_reads == 0


def test_namespace_entries_whose_files_are_gone_do_not_own_the_namespace(
    tmp_path: Path,
) -> None:
    site = tmp_path / "site-packages"
    stale = _install(
        site,
        "stackemic-removed",
        {"stackemic_removed_notes.txt": ""},
        missing=("stackemic/removed.py",),
    )

    assert artifact_module._distribution_owns_namespace(stale, "stackemic") is False
    assert stale.files_reads == 0


def test_namespace_owner_without_record_uses_its_egg_info_file_list(tmp_path: Path) -> None:
    site = tmp_path / "site-packages"
    egg_info = site / "stackemic_legacy.egg-info"
    egg_info.mkdir(parents=True)
    (egg_info / "PKG-INFO").write_text(
        "Metadata-Version: 1.2\nName: stackemic-legacy\nVersion: 1.0.0\n",
        encoding="utf-8",
    )
    (egg_info / "SOURCES.txt").write_text("stackemic/legacy.py\n", encoding="utf-8")
    (site / "stackemic").mkdir()
    (site / "stackemic" / "legacy.py").write_text("LEGACY = 1\n", encoding="utf-8")
    legacy = _CountingDistribution(egg_info)

    assert artifact_module._distribution_owns_namespace(legacy, "stackemic") is True
    assert legacy.files_reads == 1
