from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest

from packages.stackemic.tests import conftest as suite_conftest
from packages.stackemic.tests.artifact_guard import (
    ArtifactRoot,
    collect_unexpected_artifacts,
    default_cache_dir,
)


def test_repository_root_artifacts_are_reported_separately(tmp_path: Path) -> None:
    repository_root = tmp_path / "repository"
    package_root = repository_root / "packages" / "stackemic"
    package_root.mkdir(parents=True)
    repository_database = repository_root / "runtime.db"
    repository_database.touch()

    artifacts = collect_unexpected_artifacts(
        (
            ArtifactRoot("repository root", repository_root),
            ArtifactRoot("package root", package_root),
        )
    )

    assert artifacts == {"repository root": (repository_database,)}


def test_package_root_artifacts_are_reported_separately(tmp_path: Path) -> None:
    repository_root = tmp_path / "repository"
    package_root = repository_root / "packages" / "stackemic"
    package_root.mkdir(parents=True)
    package_cache = package_root / "tmpcache-local"
    package_cache.mkdir()

    artifacts = collect_unexpected_artifacts(
        (
            ArtifactRoot("repository root", repository_root),
            ArtifactRoot("package root", package_root),
        )
    )

    assert artifacts == {"package root": (package_cache,)}


def test_nested_artifacts_do_not_trigger_root_guard(tmp_path: Path) -> None:
    repository_root = tmp_path / "repository"
    package_root = repository_root / "packages" / "stackemic"
    nested_root = repository_root / ".test-data"
    package_root.mkdir(parents=True)
    nested_root.mkdir()
    (nested_root / "allowed.db").touch()

    artifacts = collect_unexpected_artifacts(
        (
            ArtifactRoot("repository root", repository_root),
            ArtifactRoot("package root", package_root),
        )
    )

    assert artifacts == {}


def test_default_cache_is_repository_scoped(tmp_path: Path) -> None:
    assert default_cache_dir(tmp_path) == tmp_path / ".test-data" / "stackemic-cache"


def test_session_start_fails_for_existing_root_artifacts(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    database = tmp_path / "existing.db"
    database.touch()
    monkeypatch.setattr(
        suite_conftest,
        "_ARTIFACT_ROOTS",
        (ArtifactRoot("repository root", tmp_path),),
    )

    with pytest.raises(pytest.exit.Exception, match="before test session") as raised:
        suite_conftest.pytest_sessionstart(SimpleNamespace())

    assert raised.value.returncode == pytest.ExitCode.TESTS_FAILED


def test_session_finish_fails_for_created_root_artifacts(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    database = tmp_path / "created.db"
    database.touch()
    messages: list[str] = []
    reporter = SimpleNamespace(write_line=messages.append)
    plugin_manager = SimpleNamespace(get_plugin=lambda _name: reporter)
    session = SimpleNamespace(
        config=SimpleNamespace(pluginmanager=plugin_manager),
        exitstatus=pytest.ExitCode.OK,
    )
    monkeypatch.setattr(
        suite_conftest,
        "_ARTIFACT_ROOTS",
        (ArtifactRoot("Stackemic package root", tmp_path),),
    )

    suite_conftest.pytest_sessionfinish(session, int(pytest.ExitCode.OK))

    assert session.exitstatus == pytest.ExitCode.TESTS_FAILED
    assert messages and "after test session" in messages[0]
