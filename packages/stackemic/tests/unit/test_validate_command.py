from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import pytest
from sqlalchemy import text
from stackemic import BaseModel
from stackemic.schema import CheckConstraint, Column, String
from stackemic.tooling.commands.validate import _validate_db_against_freeze
from stackemic.tooling.freeze.spec import build_model_entry


class _Engine:
    pass


class _Inspector:
    def __init__(
        self,
        *,
        columns,
        indexes=None,
        unique_constraints=None,
        foreign_keys=None,
        checks=None,
        primary_key=None,
    ) -> None:
        self._columns = columns
        self._indexes = indexes or []
        self._unique_constraints = unique_constraints or []
        self._foreign_keys = foreign_keys or []
        self._checks = checks or []
        self._primary_key = primary_key or {
            "constrained_columns": ["id"],
            "name": "pk_users",
        }

    def has_table(self, table: str) -> bool:
        return table == "users"

    def get_columns(self, table: str):
        return list(self._columns)

    def get_indexes(self, table: str):
        return list(self._indexes)

    def get_unique_constraints(self, table: str):
        return list(self._unique_constraints)

    def get_foreign_keys(self, table: str):
        return list(self._foreign_keys)

    def get_check_constraints(self, table: str):
        return list(self._checks)

    def get_pk_constraint(self, table: str):
        return dict(self._primary_key)


def _write_freeze(tmp_path: Path, payload: dict) -> Path:
    freeze_path = tmp_path / "freeze.json"
    freeze_path.write_text(json.dumps(payload), encoding="utf-8")
    return freeze_path


def _patch_inspector(monkeypatch: pytest.MonkeyPatch, inspector: _Inspector) -> None:
    monkeypatch.setattr(
        "stackemic.databases.SQLite.build",
        lambda _self: SimpleNamespace(engine=_Engine()),
    )
    monkeypatch.setattr("sqlalchemy.inspect", lambda _engine: inspector)


def _strict_freeze() -> dict:
    return {
        "models": [
            {
                "table": "users",
                "fields": [
                    {
                        "name": "id",
                        "type": "int",
                        "type_family": "int",
                        "pk": True,
                        "nullable": False,
                    },
                    {
                        "name": "email",
                        "type": "str",
                        "type_family": "str",
                        "nullable": False,
                        "unique": True,
                    },
                    {
                        "name": "age",
                        "type": "int",
                        "type_family": "int",
                        "nullable": True,
                        "has_default": True,
                        "default": "18",
                    },
                    {"name": "status", "type": "str", "type_family": "str", "nullable": True},
                ],
                "primary_key": {"columns": ["id"], "name": "pk_users"},
                "unique_constraints": [{"columns": ["email"], "name": "uq_users_email"}],
                "checks": [{"name": "ck_users_status", "sqltext": "status IN ('draft', 'live')"}],
            }
        ]
    }


def test_build_model_entry_emits_pk_default_unique_and_checks() -> None:
    class Account(BaseModel):
        __tablename__ = "validate_accounts"
        email: str = Column(
            String(255), unique=True, nullable=False, server_default=text("'noreply@example.com'")
        )
        status: str
        __constraints__ = [
            CheckConstraint(
                "status IN ('draft', 'live')",
                name="ck_validate_accounts_status",
            )
        ]

    entry = build_model_entry(Account)
    fields = {field["name"]: field for field in entry["fields"]}

    assert entry["primary_key"] == {
        "columns": ["id"],
        "name": "pk_validate_accounts",
    }
    assert fields["id"]["type"] == "str"
    assert fields["email"]["unique"] is True
    assert fields["email"]["has_default"] is True
    assert fields["email"]["default"] == "noreply@example.com"
    assert any(constraint["columns"] == ["email"] for constraint in entry["unique_constraints"])
    assert any(check["name"] == "ck_validate_accounts_status" for check in entry["checks"])


def test_validate_db_against_freeze_rejects_type_mismatch(tmp_path, monkeypatch, capsys) -> None:
    freeze_path = _write_freeze(tmp_path, _strict_freeze())
    _patch_inspector(
        monkeypatch,
        _Inspector(
            columns=[
                {"name": "id", "type": "INTEGER", "nullable": False, "default": None},
                {"name": "email", "type": "INTEGER", "nullable": False, "default": None},
                {"name": "age", "type": "INTEGER", "nullable": True, "default": "18"},
                {"name": "status", "type": "TEXT", "nullable": True, "default": None},
            ],
            unique_constraints=[{"column_names": ["email"], "name": "uq_users_email"}],
            checks=[{"sqltext": "status IN ('draft', 'live')", "name": "ck_users_status"}],
        ),
    )

    with pytest.raises(SystemExit) as exc:
        _validate_db_against_freeze("sqlite:///tmp.db", str(freeze_path), strict=True)
    assert exc.value.code == 2
    assert "column email type mismatch" in capsys.readouterr().out


def test_validate_db_against_freeze_rejects_nullability_and_primary_key_mismatch(
    tmp_path, monkeypatch, capsys
) -> None:
    freeze_path = _write_freeze(tmp_path, _strict_freeze())
    _patch_inspector(
        monkeypatch,
        _Inspector(
            columns=[
                {"name": "id", "type": "INTEGER", "nullable": True, "default": None},
                {"name": "email", "type": "TEXT", "nullable": True, "default": None},
                {"name": "age", "type": "INTEGER", "nullable": True, "default": "18"},
                {"name": "status", "type": "TEXT", "nullable": True, "default": None},
            ],
            primary_key={"constrained_columns": []},
            unique_constraints=[{"column_names": ["email"], "name": "uq_users_email"}],
            checks=[{"sqltext": "status IN ('draft', 'live')", "name": "ck_users_status"}],
        ),
    )

    with pytest.raises(SystemExit) as exc:
        _validate_db_against_freeze("sqlite:///tmp.db", str(freeze_path), strict=True)
    assert exc.value.code == 2
    output = capsys.readouterr().out
    assert "column id nullability mismatch" in output
    assert "primary key mismatch" in output
    assert "column email nullability mismatch" in output


def test_validate_db_against_freeze_rejects_default_unique_and_check_mismatch(
    tmp_path, monkeypatch, capsys
) -> None:
    freeze_path = _write_freeze(tmp_path, _strict_freeze())
    _patch_inspector(
        monkeypatch,
        _Inspector(
            columns=[
                {"name": "id", "type": "INTEGER", "nullable": False, "default": None},
                {"name": "email", "type": "TEXT", "nullable": False, "default": None},
                {"name": "age", "type": "INTEGER", "nullable": True, "default": None},
                {"name": "status", "type": "TEXT", "nullable": True, "default": None},
            ],
        ),
    )

    with pytest.raises(SystemExit) as exc:
        _validate_db_against_freeze("sqlite:///tmp.db", str(freeze_path), strict=True)
    assert exc.value.code == 2
    output = capsys.readouterr().out
    assert "column age default mismatch" in output
    assert "missing unique constraint uq_users_email on (email)" in output
    assert "missing check constraint ck_users_status" in output
