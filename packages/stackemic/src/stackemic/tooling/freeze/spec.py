from __future__ import annotations

import hashlib
import json
from datetime import datetime, timezone
from typing import Any, Dict, List, Type

from sqlalchemy import (
    CheckConstraint,
    ForeignKeyConstraint,
    UniqueConstraint,
)
from sqlalchemy.dialects import sqlite

from stackemic.databases.sql_canonical import canonicalize_sql_predicate


def _type_label(py: Any) -> str:
    try:
        if py is int:
            return "int"
        if py is float:
            return "float"
        if py is bool:
            return "bool"
        if py is str:
            return "str"
        # Dict and list are the important JSON-bearing types
        if py in (dict,):
            return "dict"
        if py in (list,):
            return "list"
        # datetime support
        if (
            getattr(py, "__module__", "") == "datetime"
            and getattr(py, "__name__", "") == "datetime"
        ):
            return "datetime"
        # Generic repr fallback
        return getattr(py, "__name__", str(py))
    except Exception:
        return str(py)


def _canonical_dumps(obj: Any) -> str:
    return json.dumps(obj, sort_keys=True, separators=(",", ":"))


def _hash(obj: Any) -> str:
    return hashlib.sha256(_canonical_dumps(obj).encode("utf-8")).hexdigest()


def _require_sqlite(dialect: str) -> None:
    if str(dialect).strip().lower() != "sqlite":
        raise ValueError("Stackemic freeze supports only the sqlite dialect.")


def _db_type_for_label(label: str, dialect: str) -> str:
    _require_sqlite(dialect)
    t = (label or "").lower()
    if t in ("int", "integer"):
        return "INTEGER"
    if t in ("float", "real", "double"):
        return "REAL"
    if t in ("bool", "boolean"):
        return "INTEGER"
    if t in ("datetime",):
        return "TEXT"
    if t in ("dict", "list"):
        return "TEXT"
    return "TEXT"


def _type_label_from_sqla(column_type: Any) -> str:
    text = f"{type(column_type).__name__} {column_type}".lower()
    if "json" in text:
        return "dict"
    if "bool" in text:
        return "bool"
    if "int" in text:
        return "int"
    if any(token in text for token in ("float", "real", "double")):
        return "float"
    if any(token in text for token in ("datetime", "timestamp")):
        return "datetime"
    if "date" in text and "datetime" not in text:
        return "date"
    if "time" in text and "datetime" not in text and "timestamp" not in text:
        return "time"
    if any(token in text for token in ("binary", "blob", "largebinary")):
        return "bytes"
    if any(token in text for token in ("numeric", "decimal")):
        return "numeric"
    return "str"


def _compile_db_type(column_type: Any, dialect: str) -> str:
    _require_sqlite(dialect)
    dialect_obj = sqlite.dialect()
    try:
        return str(column_type.compile(dialect=dialect_obj))
    except Exception:
        return _db_type_for_label(_type_label_from_sqla(column_type), dialect)


def _normalize_default_value(value: Any) -> str | None:
    if value is None:
        return None
    if callable(value):
        return getattr(value, "__name__", "<callable>")
    text = str(value).strip()
    while len(text) >= 2 and text[0] == text[-1] and text[0] in {"'", '"'}:
        text = text[1:-1].strip()
    return text or None


def _column_default_details(column: Any) -> tuple[bool, str | None, str | None]:
    server_default = getattr(column, "server_default", None)
    if server_default is not None:
        arg = getattr(server_default, "arg", server_default)
        return True, "server", _normalize_default_value(arg)
    default = getattr(column, "default", None)
    if default is not None:
        arg = getattr(default, "arg", default)
        return True, "client", _normalize_default_value(arg)
    return False, None, None


def _serialize_indexes(table_obj: Any) -> list[dict[str, Any]]:
    indexes: list[dict[str, Any]] = []
    for index in sorted(table_obj.indexes, key=lambda value: str(value.name or "")):
        fields = [str(column.name) for column in index.columns]
        if not fields:
            continue
        indexes.append(
            {
                "fields": fields,
                "name": str(index.name),
                "unique": bool(index.unique),
            }
        )
    return indexes


def _serialize_foreign_keys(table_obj: Any, table: str) -> list[dict[str, Any]]:
    fks: list[dict[str, Any]] = []
    constraints = sorted(
        (
            constraint
            for constraint in table_obj.constraints
            if isinstance(constraint, ForeignKeyConstraint)
        ),
        key=lambda value: str(value.name or ""),
    )
    for constraint in constraints:
        columns = [str(column.name) for column in constraint.columns]
        references = [str(element.target_fullname) for element in constraint.elements]
        if not columns or len(columns) != len(references):
            continue
        fk_entry: dict[str, Any] = {
            "columns": columns,
            "references": references,
            "name": str(constraint.name or f"fk_{table}_{'_'.join(columns)}"),
        }
        if constraint.ondelete:
            fk_entry["on_delete"] = str(constraint.ondelete).upper()
        if constraint.onupdate:
            fk_entry["on_update"] = str(constraint.onupdate).upper()
        fks.append(fk_entry)
    return fks


def _normalize_check_sql(sqltext: Any) -> str:
    return canonicalize_sql_predicate(sqltext)


def _enum_checks(table: str, enums: dict[str, Any]) -> list[dict[str, Any]]:
    checks: list[dict[str, Any]] = []
    for field_name, raw_values in enums.items():
        values: list[str] = []
        if not isinstance(raw_values, (list, tuple)):
            continue
        for entry in raw_values:
            if isinstance(entry, str):
                values.append(entry)
            elif isinstance(entry, dict):
                values.extend(str(key) for key in entry.keys())
        if not values:
            continue
        quoted = ", ".join(f"'{value}'" for value in values)
        checks.append(
            {
                "name": f"ck_{table}_{field_name}_enum",
                "sqltext": _normalize_check_sql(f"{field_name} IN ({quoted})"),
            }
        )
    return checks


def build_model_entry(model_class: Type, *, dialect: str = "sqlite") -> Dict[str, Any]:
    _require_sqlite(dialect)
    cfg = model_class.get_config()
    name = model_class.__name__
    table = cfg.get("table_name") or getattr(model_class, "__tablename__", name.lower())
    fields_meta = cfg.get("fields", {}) or {}
    magic = cfg.get("magic_variables", {}) or {}
    table_obj = getattr(model_class, "__table__", None)
    single_unique_columns = {
        str(next(iter(constraint.columns)).name)
        for constraint in getattr(table_obj, "constraints", ())
        if isinstance(constraint, UniqueConstraint) and len(constraint.columns) == 1
    }

    fields: List[Dict[str, Any]] = []
    if table_obj is not None:
        for column in table_obj.columns:
            label = _type_label_from_sqla(column.type)
            has_default, default_kind, default_value = _column_default_details(column)
            field_entry = {
                "name": column.name,
                "type": label,
                "type_family": label,
                "db_type": _compile_db_type(column.type, dialect),
                "nullable": bool(column.nullable),
                "pk": bool(column.primary_key),
                "unique": bool(getattr(column, "unique", False))
                or str(column.name) in single_unique_columns,
            }
            if has_default:
                field_entry["has_default"] = True
                field_entry["default_kind"] = default_kind
                if default_value is not None:
                    field_entry["default"] = default_value
            fields.append(field_entry)
    else:
        fields.append(
            {"name": "id", "type": "int", "type_family": "int", "pk": True, "nullable": False}
        )
        for fname, finfo in fields_meta.items():
            if fname.startswith("_") or fname == "id":
                continue
            py = finfo.get("python_type") or finfo.get("type_annotation")
            label = _type_label(py)
            field_entry = {
                "name": fname,
                "type": label,
                "type_family": label,
                "db_type": _db_type_for_label(label, dialect),
                "nullable": bool(finfo.get("nullable", False)),
            }
            if finfo.get("has_default"):
                default_value = _normalize_default_value(finfo.get("default"))
                field_entry["has_default"] = True
                if default_value is not None:
                    field_entry["default"] = default_value
            fields.append(field_entry)

    enums = getattr(model_class, "__enums__", {}) or magic.get("__enums__", {}) or {}
    indexes = _serialize_indexes(table_obj) if table_obj is not None else []
    fks = _serialize_foreign_keys(table_obj, table) if table_obj is not None else []
    primary_key_columns = [field["name"] for field in fields if field.get("pk")]
    primary_key = {
        "columns": primary_key_columns,
        "name": str(
            getattr(getattr(table_obj, "primary_key", None), "name", None) or f"pk_{table}"
        ),
    }
    unique_constraints: list[dict[str, Any]] = []
    checks: list[dict[str, Any]] = []
    if table_obj is not None:
        seen_unique: set[tuple[str, ...]] = set()
        for constraint in table_obj.constraints:
            if isinstance(constraint, UniqueConstraint):
                columns = [column.name for column in constraint.columns]
                key = tuple(columns)
                if columns and key not in seen_unique:
                    seen_unique.add(key)
                    unique_constraints.append(
                        {
                            "columns": columns,
                            "name": str(
                                constraint.name
                                or f"uq_{table}_{'_'.join(str(value) for value in columns)}"
                            ),
                        }
                    )
            if isinstance(constraint, CheckConstraint):
                sqltext = _normalize_check_sql(constraint.sqltext)
                if sqltext:
                    checks.append(
                        {
                            "name": str(constraint.name or f"ck_{table}_{len(checks) + 1}"),
                            "sqltext": sqltext,
                        }
                    )
        for field in fields:
            if field.get("unique"):
                key = (field["name"],)
                if key not in seen_unique:
                    seen_unique.add(key)
                    unique_constraints.append(
                        {
                            "columns": [field["name"]],
                            "name": f"uq_{table}_{field['name']}",
                        }
                    )
    checks.extend(
        check
        for check in _enum_checks(table, enums)
        if check["sqltext"] not in {entry["sqltext"] for entry in checks}
    )
    # Optional rename hints
    # Prefer value from magic variables; fallback to class attribute for hints not captured by magic extraction
    rename = magic.get("__rename__", {}) or getattr(model_class, "__rename__", {}) or {}

    entry = {
        "name": name,
        "table": table,
        "fields": fields,
        "primary_key": primary_key,
        "unique_constraints": unique_constraints,
        "enums": enums,
        "indexes": indexes,
        "fks": fks,
        "checks": checks,
        "hints": {"rename": rename} if rename else {},
    }
    entry["hash"] = _hash(entry)
    return entry


def build_freeze_spec(models: List[Type], dialect: str = "sqlite") -> Dict[str, Any]:
    _require_sqlite(dialect)
    meta: Dict[str, Any] = {
        "stackemic_version": "dev",
        "created_at": datetime.now(tz=timezone.utc).isoformat(),
        "dialect": dialect,
        "models": [],
    }
    for m in models:
        try:
            entry = build_model_entry(m, dialect=dialect)
            meta["models"].append(entry)
        except Exception:
            continue
    meta["hash"] = _hash(meta)
    return meta
