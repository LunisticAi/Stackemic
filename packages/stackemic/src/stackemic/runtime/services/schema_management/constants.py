from __future__ import annotations

SCHEMA_CODE_NOT_READY = "schema_not_ready"
SCHEMA_CODE_DATABASE_MISSING = "database_missing"
SCHEMA_CODE_DATABASE_UNAVAILABLE = "database_unavailable"
SCHEMA_CODE_REVISIONS_MISSING = "schema_revisions_missing"
SCHEMA_CODE_LOCK_FAILED = "schema_lock_failed"

DB_READINESS_FAILURE_CODES = {
    SCHEMA_CODE_DATABASE_MISSING,
    SCHEMA_CODE_DATABASE_UNAVAILABLE,
    SCHEMA_CODE_NOT_READY,
    "session_probe_unavailable",
    "session_probe_failed",
}
