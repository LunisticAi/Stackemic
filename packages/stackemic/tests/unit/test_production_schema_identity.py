from __future__ import annotations

from pathlib import Path

import pytest
from stackemic.databases.sqlite import SQLite
from stackemic.runtime import stackemic as stackemic_module
from stackemic.runtime.services.schema_management.config import (
    SchemaManagementConfig,
)


def _verified_app(
    *,
    database: Path,
    project_key: str | None = "users-api",
    project_root: Path | str | None,
) -> object:
    application_type = getattr(stackemic_module, "Stackemic")
    return application_type(
        project_key,
        stacks=[],
        database=SQLite(str(database)),
        mode="prod",
        schema_management=SchemaManagementConfig(mode="verify"),
        project_root=project_root,
    )


def test_file_verified_runtime_requires_explicit_project_key(
    tmp_path: Path,
) -> None:
    database = tmp_path / "production.sqlite3"

    with pytest.raises(ValueError, match="project_key must be a nonblank string"):
        _verified_app(
            database=database,
            project_key=None,
            project_root=tmp_path,
        )

    assert not database.exists()


@pytest.mark.parametrize("configured_root", [None, "."])
def test_file_verified_runtime_requires_explicit_absolute_project_root(
    configured_root: str | None,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    database = tmp_path / "production.sqlite3"
    monkeypatch.chdir(tmp_path)

    with pytest.raises(
        ValueError,
        match="explicit absolute existing project_root",
    ):
        _verified_app(
            database=database,
            project_root=configured_root,
        )

    assert not database.exists()


def test_file_verified_runtime_requires_canonical_application_identity(
    tmp_path: Path,
) -> None:
    database = tmp_path / "production.sqlite3"

    with pytest.raises(ValueError, match="surrounding whitespace"):
        _verified_app(
            database=database,
            project_key=" users-api",
            project_root=tmp_path,
        )

    assert not database.exists()
