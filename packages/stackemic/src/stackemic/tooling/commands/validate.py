"""Validation helpers for Stackemic CLI tooling."""

from __future__ import annotations

from typing import Any, Dict, List

from stackemic.databases.sql_canonical import canonicalize_sql_predicate


def _normalize_type_family(value: Any) -> str:
    text = f"{type(value).__name__} {value}".lower()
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


def _normalize_default_value(value: Any) -> str | None:
    if value is None:
        return None
    text = str(value).strip()
    while len(text) >= 2 and text[0] == text[-1] and text[0] in {"'", '"'}:
        text = text[1:-1].strip()
    return text or None


def _normalize_check_sql(sqltext: Any) -> str:
    return canonicalize_sql_predicate(sqltext)


def _expected_pk(entry: Dict[str, Any]) -> tuple[list[str], str]:
    primary_key = entry.get("primary_key") or {}
    if not isinstance(primary_key, dict):
        raise ValueError("freeze primary_key must be an object with columns and name")
    columns = primary_key.get("columns") or []
    name = str(primary_key.get("name") or "").strip()
    if not name:
        raise ValueError("freeze primary_key must declare a non-empty name")
    return sorted(column for column in columns if isinstance(column, str)), name


def _expected_unique_shapes(entry: Dict[str, Any]) -> set[tuple[tuple[str, ...], str]]:
    shapes: set[tuple[tuple[str, ...], str]] = set()
    for constraint in entry.get("unique_constraints", []) or []:
        if not isinstance(constraint, dict):
            continue
        columns = tuple(
            sorted(col for col in (constraint.get("columns") or []) if isinstance(col, str))
        )
        name = str(constraint.get("name") or "").strip()
        if columns and name:
            shapes.add((columns, name))
    return shapes


def _expected_index_shapes(entry: Dict[str, Any]) -> set[tuple[str, tuple[str, ...], bool]]:
    shapes: set[tuple[str, tuple[str, ...], bool]] = set()
    for raw in entry.get("indexes", []) or []:
        if isinstance(raw, dict):
            columns = tuple(
                sorted(col for col in (raw.get("fields") or []) if isinstance(col, str))
            )
            unique = bool(raw.get("unique", False))
        elif isinstance(raw, (list, tuple)):
            columns = tuple(sorted(col for col in raw if isinstance(col, str)))
            unique = False
        elif isinstance(raw, str):
            columns = (raw,)
            unique = False
        else:
            columns = ()
            unique = False
        name = str(raw.get("name") or "").strip() if isinstance(raw, dict) else ""
        if columns and name:
            shapes.add((name, columns, unique))
    return shapes


def _expected_checks(entry: Dict[str, Any]) -> dict[str, str]:
    checks: dict[str, str] = {}
    for raw in entry.get("checks", []) or []:
        if not isinstance(raw, dict):
            continue
        sqltext = _normalize_check_sql(raw.get("sqltext"))
        if sqltext:
            checks[sqltext] = raw.get("name") or sqltext
    return checks


def _validate_db_against_freeze(db_url: str, freeze_path: str, *, strict: bool = True) -> None:
    import json as _json

    try:
        with open(freeze_path, "r", encoding="utf-8") as f:
            freeze = _json.load(f)
    except Exception as exc:
        raise SystemExit(f"validate: cannot read freeze file: {exc}") from exc

    try:
        from sqlalchemy import inspect

        from stackemic.databases import SQLite
    except Exception as exc:
        raise SystemExit(f"validate: SQLAlchemy import error: {exc}") from exc

    try:
        runtime = SQLite(db_url=db_url).build()
    except (TypeError, ValueError) as exc:
        raise SystemExit(f"validate: SQLite database URL required: {exc}") from exc
    insp = inspect(runtime.engine)
    errors: List[str] = []

    for m in freeze.get("models", []) or []:
        table = m.get("table")
        if not table:
            continue
        if not insp.has_table(table):
            errors.append(f"missing table: {table}")
            continue

        expected_fields = {
            field.get("name"): field
            for field in (m.get("fields", []) or [])
            if isinstance(field, dict) and isinstance(field.get("name"), str)
        }
        try:
            db_column_entries = insp.get_columns(table)
        except Exception:
            db_column_entries = []
        db_cols = {
            column.get("name"): column
            for column in db_column_entries
            if isinstance(column, dict) and isinstance(column.get("name"), str)
        }

        missing_cols = sorted(
            name for name in (set(expected_fields) - set(db_cols)) if isinstance(name, str)
        )
        if missing_cols:
            errors.append(f"table {table} missing cols: {', '.join(missing_cols)}")
        for column_name, field in expected_fields.items():
            db_column = db_cols.get(column_name)
            if db_column is None:
                continue
            expected_type = str(field.get("type_family") or field.get("type") or "").strip().lower()
            actual_type = _normalize_type_family(db_column.get("type"))
            if expected_type and expected_type != actual_type:
                errors.append(
                    f"table {table} column {column_name} type mismatch: expected {expected_type}, got {actual_type}"
                )
            expected_nullable = bool(field.get("nullable", False))
            actual_nullable = bool(db_column.get("nullable", True))
            if expected_nullable != actual_nullable:
                errors.append(
                    f"table {table} column {column_name} nullability mismatch: expected nullable={expected_nullable}, got nullable={actual_nullable}"
                )

        if strict:
            expected_pk, expected_pk_name = _expected_pk(m)
            try:
                actual_pk_entry = insp.get_pk_constraint(table) or {}
                actual_pk = sorted(
                    col
                    for col in actual_pk_entry.get("constrained_columns", [])
                    if isinstance(col, str)
                )
                actual_pk_name = str(actual_pk_entry.get("name") or "")
            except Exception as exc:
                raise SystemExit(
                    f"validate: cannot inspect primary key for table '{table}': {exc}"
                ) from exc
            if expected_pk != actual_pk or expected_pk_name != actual_pk_name:
                errors.append(
                    f"table {table} primary key mismatch: expected {expected_pk_name} "
                    f"({', '.join(expected_pk)}), got {actual_pk_name or '<unnamed>'} "
                    f"({', '.join(actual_pk)})"
                )

            for column_name, field in expected_fields.items():
                db_column = db_cols.get(column_name)
                if db_column is None:
                    continue
                if field.get("default_kind") == "client":
                    continue
                expected_has_default = bool(field.get("has_default", False))
                actual_default = _normalize_default_value(db_column.get("default"))
                actual_has_default = actual_default is not None
                if expected_has_default != actual_has_default:
                    errors.append(
                        f"table {table} column {column_name} default mismatch: expected default={expected_has_default}, got default={actual_has_default}"
                    )
                    continue
                expected_default = _normalize_default_value(field.get("default"))
                if (
                    expected_has_default
                    and expected_default is not None
                    and expected_default != actual_default
                ):
                    errors.append(
                        f"table {table} column {column_name} default value mismatch: expected {expected_default}, got {actual_default}"
                    )

            try:
                db_indexes = insp.get_indexes(table) or []
            except Exception as exc:
                raise SystemExit(
                    f"validate: cannot inspect indexes for table '{table}': {exc}"
                ) from exc
            try:
                db_unique_constraints = insp.get_unique_constraints(table) or []
            except Exception as exc:
                raise SystemExit(
                    f"validate: cannot inspect unique constraints for table '{table}': {exc}"
                ) from exc
            db_index_shapes = {
                (
                    str(entry.get("name") or ""),
                    tuple(
                        sorted(
                            col for col in (entry.get("column_names") or []) if isinstance(col, str)
                        )
                    ),
                    bool(entry.get("unique", False)),
                )
                for entry in db_indexes
                if isinstance(entry, dict)
            }
            db_unique_shapes = {
                (
                    tuple(
                        sorted(
                            col for col in (entry.get("column_names") or []) if isinstance(col, str)
                        )
                    ),
                    str(entry.get("name") or ""),
                )
                for entry in db_unique_constraints
                if isinstance(entry, dict)
            }
            for columns, name in _expected_unique_shapes(m):
                if (columns, name) not in db_unique_shapes:
                    errors.append(
                        f"table {table} missing unique constraint {name} on ({', '.join(columns)})"
                    )
            for name, columns, unique in _expected_index_shapes(m):
                if (name, columns, unique) not in db_index_shapes:
                    errors.append(
                        f"table {table} missing index {name} on ({', '.join(columns)}) unique={unique}"
                    )

            try:
                fk_defs = m.get("fks") or []
                if fk_defs:
                    db_fks = insp.get_foreign_keys(table) or []
                    db_fk_norm: List[Dict[str, Any]] = []
                    for fk in db_fks:
                        constrained_columns = [
                            col
                            for col in (fk.get("constrained_columns") or [])
                            if isinstance(col, str)
                        ]
                        db_referred_columns = [
                            col
                            for col in (fk.get("referred_columns") or [])
                            if isinstance(col, str)
                        ]
                        db_fk_norm.append(
                            {
                                "constrained": tuple(constrained_columns),
                                "referred_table": fk.get("referred_table"),
                                "referred_columns": tuple(db_referred_columns),
                                "name": fk.get("name"),
                            }
                        )
                    for fk in fk_defs:
                        columns = tuple(
                            column
                            for column in (fk.get("columns") or [])
                            if isinstance(column, str)
                        )
                        references = tuple(
                            reference
                            for reference in (fk.get("references") or [])
                            if isinstance(reference, str)
                        )
                        if not columns or len(columns) != len(references):
                            continue
                        remote_tables = {
                            reference.rsplit(".", 1)[0]
                            for reference in references
                            if "." in reference
                        }
                        referred_columns = tuple(
                            reference.rsplit(".", 1)[1]
                            for reference in references
                            if "." in reference
                        )
                        if len(remote_tables) != 1 or len(referred_columns) != len(references):
                            continue
                        remote_table = next(iter(remote_tables))
                        if not any(
                            existing["constrained"] == columns
                            and existing["referred_table"] == remote_table
                            and existing["referred_columns"] == referred_columns
                            and existing["name"] == fk.get("name")
                            for existing in db_fk_norm
                        ):
                            errors.append(
                                f"table {table} missing FK {fk.get('name')} "
                                f"({', '.join(columns)}) -> ({', '.join(references)})"
                            )
            except Exception as exc:
                raise SystemExit(
                    f"validate: cannot inspect foreign keys for table '{table}': {exc}"
                ) from exc

            try:
                db_checks = insp.get_check_constraints(table) or []
            except Exception as exc:
                raise SystemExit(
                    f"validate: cannot inspect check constraints for table '{table}': {exc}"
                ) from exc
            db_check_sql = {
                (
                    _normalize_check_sql(entry.get("sqltext")),
                    str(entry.get("name") or ""),
                )
                for entry in db_checks
                if isinstance(entry, dict) and entry.get("sqltext")
            }
            for normalized_sql, check_name in _expected_checks(m).items():
                if (normalized_sql, check_name) not in db_check_sql:
                    errors.append(f"table {table} missing check constraint {check_name}")

    if errors:
        for err_msg in errors:
            print(f"ERROR: {err_msg}")
        raise SystemExit(2)

    print("Validation OK")


def handle_validate(args: Any) -> int:
    strict_mode = not bool(getattr(args, "loose", False))
    _validate_db_against_freeze(args.db_url, args.freeze, strict=strict_mode)
    return 0


__all__ = ["_validate_db_against_freeze", "handle_validate"]
