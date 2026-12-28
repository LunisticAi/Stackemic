from __future__ import annotations

from pathlib import Path

ROOT = Path(__file__).resolve().parents[4]

REMOVED_COMMANDS = (
    "stackemic migrate plan",
    "stackemic migrate ensure",
    "stackemic migrate verify",
    "stackemic migrate checkpoint",
    "--plan-id",
    "--project-key",
)
MIGRATION_DOC = "docs/user/09-operate/04-migrations-and-recovery.md"
MIGRATION_TEMPLATE = ".docsdoc/templates/user/09-operate/04-migrations-and-recovery.mdx"


def _read(rel_path: str) -> str:
    return (ROOT / rel_path).read_text(encoding="utf-8")


def _normalized(rel_path: str) -> str:
    return " ".join(_read(rel_path).split())


def test_active_docs_expose_only_the_alembic_commands() -> None:
    checked_docs = [
        _read("README.md"),
        _read("ARCHITECTURE.md"),
        _read("CONTRIBUTING.md"),
        _read(MIGRATION_DOC),
        _read("docs/user/09-operate/03-production.md"),
        _read("docs/user/09-operate/05-schema-lifecycle.md"),
        _read("docs/user/09-operate/08-troubleshooting.md"),
        _read("docs/developer/03-operations/01-ci.md"),
    ]

    for text in checked_docs:
        for command in REMOVED_COMMANDS:
            assert command not in text

    operations = _read(MIGRATION_DOC)
    for command in ("init", "upgrade", "reset"):
        assert f"stackemic migrate {command}" in operations
    for command in ("revision --autogenerate", "upgrade heads", "check", "stamp heads"):
        assert f"alembic {command}" in operations
    for removed in ("status", "revision", "check", "stamp"):
        assert f"stackemic migrate {removed}" not in operations
    assert "migration manifest" not in operations.lower()
    assert "framework_components" not in operations


def test_migration_docs_explain_the_alembic_path_and_the_receipt() -> None:
    for text in (_read(MIGRATION_DOC), _read(MIGRATION_TEMPLATE)):
        assert "alembic revision --autogenerate" in text
        assert "alembic check" in text
        assert "stackemic migrate upgrade --app A" in text
        assert "PRAGMA integrity_check" in text
        assert "database_identity" in text
        assert "migration_maintenance_active" in text
        assert "migration_runtime_active" in text


def test_docs_separate_bootstrap_verify_and_the_production_rule() -> None:
    lifecycle = _read("docs/user/09-operate/05-schema-lifecycle.md")
    bootstrap = _normalized("docs/user/09-operate/06-bootstrap.md")

    assert 'SchemaManagementConfig(mode="bootstrap")' in lifecycle
    assert 'SchemaManagementConfig(mode="verify")' in lifecycle
    assert "Production rejects `bootstrap`" in lifecycle
    assert "schema_not_ready" in lifecycle
    assert "_stackemic_framework_version" not in lifecycle
    assert "`alembic_version`" in lifecycle
    assert 'SchemaManagementConfig(mode="verify")' in bootstrap
    assert '`mode="auto"` is the default.' in bootstrap
    assert "Production defaults disable all runtime tools." in bootstrap
    assert "/_stackemic/artifacts" in bootstrap
    assert "/_stackemic/devtools/view" in bootstrap
    assert "/_stackemic/runtime" in bootstrap


def test_docs_define_backup_restore_and_failure_recovery() -> None:
    migration = _normalized(MIGRATION_DOC)
    production = _normalized("docs/user/09-operate/03-production.md")

    for required in (
        "## Restore a backup",
        "Copy the backup file over the database file.",
        "`<database directory>/<database file name>.backups/`",
        "A crash during `stackemic migrate upgrade` leaves the database at its old revisions.",
        "SQLite rolls back its journal",
        "`stackemic.databases.backups.verify_backup`",
        "`migration_alembic_failed`",
        "`schema_revisions_missing`",
    ):
        assert required in migration
    assert "stackemic migrate upgrade" in production
    assert "backup" in production


def test_docs_describe_stamp_for_a_database_that_a_start_built() -> None:
    migration = _read(MIGRATION_DOC)

    assert "alembic stamp heads" in migration
    assert "stackemic migrate reset" in migration
    assert "stackemic migrate convert" not in migration
    assert "framework_schema_unsupported" not in migration
    assert "migration_convert_refused" not in migration


def test_docs_require_the_migration_suites_in_ci() -> None:
    ci = _read("docs/developer/03-operations/01-ci.md")

    for suite in (
        "test_migration_contract.py",
        "test_framework_migrations.py",
        "test_retained_databases.py",
    ):
        assert suite in ci
    assert "alembic upgrade heads && alembic check" in ci
    assert "stackemic migrate check" not in ci


def test_reference_pages_document_revisions_and_the_attestation() -> None:
    revisions = _read("docs/user/10-reference/12-migration-revisions.md")
    schema_management = _read("docs/user/10-reference/11-schema-management.md")

    assert "<project_root>/migrations/versions/*.py" in revisions
    assert "batch_alter_table" in revisions
    assert "`_stackemic_`" in revisions
    assert "STATEMENTS" not in revisions
    assert "convert" not in revisions
    for key in ("configured", "database_identity", "revisions", "verified"):
        assert f"`{key}`" in schema_management


def test_seed_notation_is_documented_as_explicit() -> None:
    lifecycle = _read(MIGRATION_DOC)

    assert 'seeds={User: [{"id": "admin", "name": "Admin"}]}' in lifecycle
    assert "never derives seed data" in lifecycle


def test_docs_define_wal_journal_mode_contract() -> None:
    options = " ".join(_read("docs/user/10-reference/05-sqlite-options.md").split())
    contributing = _read("CONTRIBUTING.md")

    assert 'journal_mode="wal"' in options
    assert "SQLiteJournalModeError" in options
    assert "do not enable WAL" not in options
    assert "keeps the journal mode of the database" in options
    assert "STACKEMIC_SQLITE_PRAGMA" not in contributing
