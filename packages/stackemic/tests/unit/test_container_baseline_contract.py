from __future__ import annotations

import json
import re
import sqlite3
import subprocess
import sys
import tomllib
from contextlib import closing
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[4]


def _read(path: Path) -> str:
    return path.read_text(encoding="utf-8")


def test_every_docker_extra_is_declared_in_stackemic_metadata() -> None:
    metadata = tomllib.loads(_read(ROOT / "packages/distributions/stackemic/pyproject.toml"))
    declared = set(metadata["project"]["optional-dependencies"])
    requested = {
        extra
        for dockerfile in ROOT.rglob("Dockerfile*")
        if "trees" not in dockerfile.relative_to(ROOT).parts
        for extra in re.findall(r"--extra\s+([A-Za-z0-9_-]+)", _read(dockerfile))
    }

    assert requested <= declared, f"Unsupported Docker extras: {sorted(requested - declared)}"


def test_container_dockerfile_enforces_hardened_baseline() -> None:
    dockerfile = _read(ROOT / "deploy" / "Dockerfile")
    ignore_rules = _read(ROOT / ".gitignore")
    head_revision = ROOT / "examples/production_baseline/migrations/versions/pb_0003.py"
    match = re.search(r"python:3\.12-slim@sha256:([a-f0-9]{64})", dockerfile)

    assert match is not None
    assert head_revision.is_file()
    assert "production_baseline/.stackemic" not in ignore_rules
    assert "placeholder" not in dockerfile
    assert "apt-get" not in dockerfile
    assert "COPY --from=uv /uv /uvx /bin/" in dockerfile
    assert "USER appuser" in dockerfile
    assert "--locked" in dockerfile or "--frozen" in dockerfile
    assert "uv.lock" in dockerfile
    assert "/app" in dockerfile
    assert "RUN chown -R 10001:10001 /app" not in dockerfile
    assert "COPY --chown=10001:10001 deploy/ /app/deploy/" in dockerfile
    assert 'ENTRYPOINT ["/bin/sh", "/app/deploy/entrypoint.sh"]' in dockerfile
    assert (
        'STACKEMIC_PRODUCTION_BASELINE_DATABASE="/var/lib/stackemic/production-baseline.sqlite3"'
        in dockerfile
    )
    assert "RUN stackemic migrate" not in dockerfile
    assert "CREATE TABLE IF NOT EXISTS" not in dockerfile


def test_docker_compose_enforces_state_recovery_and_runtime_policies() -> None:
    compose = _read(ROOT / "deploy" / "docker-compose.yml")
    probe = _read(ROOT / "deploy" / "container_healthcheck.py")

    assert "/app/deploy/container_healthcheck.py" in compose
    assert "_stackemic/ready" in probe
    assert "_stackemic/health" not in probe
    assert "x-stackemic-readiness" not in compose
    assert "healthcheck" in compose
    assert (
        "STACKEMIC_PRODUCTION_BASELINE_DATABASE: /var/lib/stackemic/production-baseline.sqlite3"
        in compose
    )
    assert "stackemic-data:/var/lib/stackemic" in compose
    assert "stackemic-backups:/var/backups/stackemic" in compose
    assert "restart: unless-stopped" in compose
    assert "stop_signal: SIGTERM" in compose
    assert "stop_grace_period: 30s" in compose
    assert "init: true" in compose
    assert 'cpus: "1.0"' in compose
    assert 'mem_limit: "512m"' in compose
    assert "pids_limit: 256" in compose
    assert re.search(
        r"^volumes:\n  stackemic-data:\n  stackemic-backups:\n?$",
        compose,
        re.MULTILINE,
    )


def test_prestart_upgrades_the_baseline_application_before_the_server_starts() -> None:
    entrypoint = _read(ROOT / "deploy/entrypoint.sh")
    prestart = _read(ROOT / "deploy/prestart.py")

    assert "python /app/deploy/prestart.py" in entrypoint
    assert entrypoint.index("python /app/deploy/prestart.py") < entrypoint.index('exec "$@"')
    assert "upgrade_application_database(load_stackemic_instance(args.app))" in prestart
    assert '"--app", default="production_baseline.app:app"' in prestart
    dockerfile = _read(ROOT / "deploy/Dockerfile")
    assert "production_baseline.app:app" in dockerfile
    assert 'PYTHONPATH="/app/examples/production_baseline/src"' in dockerfile


def test_backup_and_restore_round_trip(tmp_path: Path) -> None:
    database = tmp_path / "production.sqlite3"
    backup_directory = tmp_path / "backups"
    with closing(sqlite3.connect(database)) as connection, connection:
        connection.execute("CREATE TABLE items (id INTEGER PRIMARY KEY, name TEXT NOT NULL)")
        connection.execute("INSERT INTO items (name) VALUES ('before-backup')")

    backup_result = subprocess.run(
        [
            sys.executable,
            str(ROOT / "deploy/backup_sqlite.py"),
            "--database",
            str(database),
            "--backup-directory",
            str(backup_directory),
        ],
        check=True,
        capture_output=True,
        text=True,
    )
    receipt = json.loads(backup_result.stdout)
    backup = Path(receipt["backup"])
    assert backup.is_file()
    assert Path(receipt["receipt"]).is_file()
    assert receipt["integrity"] == "ok"
    assert len(receipt["sha256"]) == 64

    with closing(sqlite3.connect(database)) as connection, connection:
        connection.execute("DELETE FROM items")
        connection.execute("INSERT INTO items (name) VALUES ('after-backup')")

    restore_result = subprocess.run(
        [
            sys.executable,
            str(ROOT / "deploy/restore_sqlite.py"),
            "--database",
            str(database),
            "--backup",
            str(backup),
        ],
        check=True,
        capture_output=True,
        text=True,
    )
    restored = json.loads(restore_result.stdout)
    assert restored["integrity"] == "ok"
    with closing(sqlite3.connect(database)) as connection, connection:
        assert connection.execute("SELECT name FROM items").fetchall() == [("before-backup",)]


@pytest.mark.parametrize("sidecar_suffix", ["-wal", "-shm"])
def test_restore_refuses_a_database_with_live_sidecars(
    tmp_path: Path,
    sidecar_suffix: str,
) -> None:
    database = tmp_path / "production.sqlite3"
    backup_directory = tmp_path / "backups"
    with closing(sqlite3.connect(database)) as connection, connection:
        connection.execute("CREATE TABLE items (id INTEGER PRIMARY KEY)")
    backup_result = subprocess.run(
        [
            sys.executable,
            str(ROOT / "deploy/backup_sqlite.py"),
            "--database",
            str(database),
            "--backup-directory",
            str(backup_directory),
        ],
        check=True,
        capture_output=True,
        text=True,
    )
    backup = json.loads(backup_result.stdout)["backup"]
    Path(f"{database}{sidecar_suffix}").touch()

    result = subprocess.run(
        [
            sys.executable,
            str(ROOT / "deploy/restore_sqlite.py"),
            "--database",
            str(database),
            "--backup",
            backup,
        ],
        check=False,
        capture_output=True,
        text=True,
    )

    assert result.returncode != 0
    assert "database_not_quiescent" in result.stderr


def _wal_items_database(database: Path) -> None:
    connection = sqlite3.connect(database)
    try:
        assert connection.execute("PRAGMA journal_mode=WAL").fetchone() == ("wal",)
        connection.execute("CREATE TABLE items (id INTEGER PRIMARY KEY, name TEXT NOT NULL)")
        connection.execute("INSERT INTO items (name) VALUES ('before-backup')")
        connection.commit()
    finally:
        connection.close()
    assert not Path(f"{database}-wal").exists()


def _run_deploy_script(script: str, *arguments: str) -> dict:
    result = subprocess.run(
        [sys.executable, str(ROOT / "deploy" / script), *arguments],
        check=True,
        capture_output=True,
        text=True,
    )
    return json.loads(result.stdout)


def test_backup_of_stopped_wal_database_leaves_no_sidecars(tmp_path: Path) -> None:
    database = tmp_path / "production.sqlite3"
    _wal_items_database(database)

    receipt = _run_deploy_script(
        "backup_sqlite.py",
        "--database",
        str(database),
        "--backup-directory",
        str(tmp_path / "backups"),
    )

    backup = Path(receipt["backup"])
    assert receipt["integrity"] == "ok"
    for path in (database, backup):
        assert not Path(f"{path}-wal").exists()
        assert not Path(f"{path}-shm").exists()


def test_restore_of_wal_backup_produces_quiescent_target(tmp_path: Path) -> None:
    database = tmp_path / "production.sqlite3"
    _wal_items_database(database)
    receipt = _run_deploy_script(
        "backup_sqlite.py",
        "--database",
        str(database),
        "--backup-directory",
        str(tmp_path / "backups"),
    )
    connection = sqlite3.connect(database)
    try:
        connection.execute("DELETE FROM items")
        connection.commit()
    finally:
        connection.close()

    restored = _run_deploy_script(
        "restore_sqlite.py",
        "--database",
        str(database),
        "--backup",
        receipt["backup"],
    )

    assert restored["integrity"] == "ok"
    assert not Path(f"{database}-wal").exists()
    assert not Path(f"{database}-shm").exists()
    reader = sqlite3.connect(f"{database.as_uri()}?mode=ro&immutable=1", uri=True)
    try:
        assert reader.execute("SELECT name FROM items").fetchall() == [("before-backup",)]
    finally:
        reader.close()


def test_container_baseline_workflow_recreates_and_restores_state() -> None:
    workflow = _read(ROOT / ".github/workflows/container-baseline.yml")
    exercise = _read(ROOT / "deploy/exercise_container_baseline.sh")
    surface = workflow + exercise

    assert "token=\"$(python3 -c 'import secrets; print(secrets.token_urlsafe(32))')\"" in workflow
    assert "STACKEMIC_CONTAINER_SMOKE_TOKEN=$token" in workflow
    assert "container-smoke-token" not in workflow
    assert "$COMPOSE port stackemic 8000" in exercise
    assert 'BASE_URL="http://127.0.0.1:${published##*:}"' in exercise
    assert "$COMPOSE start stackemic\nresolve_base_url" in exercise
    assert '"$BASE_URL/api/items"' in exercise
    assert "Authorization: Bearer $STACKEMIC_CONTAINER_SMOKE_TOKEN" in exercise
    assert "expected unauthenticated /api/items to be rejected" in exercise
    assert "docker compose -f deploy/docker-compose.yml down" in surface
    assert "backup_sqlite.py" in exercise
    assert "restore_sqlite.py" in exercise
    assert 'map(.name) == ["persisted-before-recreate"]' in exercise


@pytest.mark.parametrize(
    "dockerfile", ["deploy/Dockerfile", "packages/adapters/iroh/tests/e2e/docker/Dockerfile"]
)
def test_image_installs_no_package_that_its_build_cannot_provide(dockerfile: str) -> None:
    """The build context is the repository, and the image has no Rust compiler: a package from
    a sibling checkout, a package that needs one, and the MCP relay cannot be installed."""
    packages = tomllib.loads(_read(ROOT / "uv.lock"))["package"]
    outside = {
        package["name"]
        for package in packages
        if any(str(value).startswith("../") for value in package["source"].values())
    }
    skipped = set(re.findall(r"--no-install-package (\S+)", _read(ROOT / dockerfile)))

    # The `stackemic` distribution requires the setup wizard, which requires `setmyvibe`.
    assert outside | {"stackemic", "stackemic-fastmcp-relay"} <= skipped
