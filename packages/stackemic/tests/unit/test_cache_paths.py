from __future__ import annotations

from pathlib import Path

import pytest
from platformdirs.macos import MacOS
from platformdirs.unix import Unix
from stackemic.paths import cache as cache_paths


def test_default_cache_disables_platformdirs_app_author(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    calls: list[tuple[str, object]] = []

    def fake_user_cache_dir(app_name: str, appauthor: object = None) -> str:
        calls.append((app_name, appauthor))
        return str(tmp_path / app_name)

    monkeypatch.delenv("STACKEMIC_CACHE_DIR", raising=False)
    monkeypatch.setattr(cache_paths, "user_cache_dir", fake_user_cache_dir)

    assert cache_paths.cache_root_candidates()[0] == (tmp_path / "stackemic").resolve()
    assert calls == [("stackemic", False)]


def test_cache_override_remains_authoritative(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    override = tmp_path / "shared-cache"
    monkeypatch.setenv("STACKEMIC_CACHE_DIR", str(override))

    assert cache_paths.cache_root_candidates() == (override.resolve(),)


@pytest.mark.parametrize("dirs_class", [MacOS, Unix])
def test_disabling_app_author_preserves_non_windows_cache_path(dirs_class: type) -> None:
    previous = dirs_class("stackemic", "stackemic").user_cache_dir
    corrected = dirs_class("stackemic", appauthor=False).user_cache_dir

    assert corrected == previous


def test_runtime_registry_root_ignores_the_cache_override(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    monkeypatch.delenv("STACKEMIC_RUNTIME_REGISTRY_DIR", raising=False)
    monkeypatch.setenv("STACKEMIC_CACHE_DIR", str(tmp_path / "project-cache"))
    monkeypatch.setattr(
        cache_paths,
        "user_cache_dir",
        lambda app_name, appauthor=None: str(tmp_path / "user" / app_name),
    )

    assert cache_paths.runtime_registry_root() == (tmp_path / "user" / "stackemic" / "runtimes")


def test_runtime_registry_override_is_authoritative(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    override = tmp_path / "registry"
    monkeypatch.setenv("STACKEMIC_RUNTIME_REGISTRY_DIR", str(override))
    monkeypatch.setenv("STACKEMIC_CACHE_DIR", str(tmp_path / "project-cache"))

    assert cache_paths.runtime_registry_root() == override.resolve()
