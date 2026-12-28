from __future__ import annotations

from pathlib import Path


def test_no_legacy_guard_keeps_executable_shebang_first() -> None:
    root = Path(__file__).resolve().parents[4]
    guard = root / "tools/no_legacy_guard.sh"
    first_line = guard.read_text(encoding="utf-8").splitlines()[0]

    assert first_line == "#!/usr/bin/env bash"


def test_no_legacy_guard_blocks_bootstrap_fields_and_auto_apply() -> None:
    root = Path(__file__).resolve().parents[4]
    guard = (root / "tools/no_legacy_guard.sh").read_text(encoding="utf-8")

    assert "stackemic\\.bootstrap|stackemic/bootstrap" in guard
    assert "stackemic\\.fields|packages/stackemic/src/stackemic/fields" in guard
    assert "mode\\\": \\\"auto_apply\\\"|mode': 'auto_apply'" in guard


def test_repository_surface_rejects_stale_paths_and_legacy_test_tree() -> None:
    root = Path(__file__).resolve().parents[4]

    files = {
        ".github/workflows/router-openapi.yml": (
            root / ".github/workflows/router-openapi.yml"
        ).read_text(encoding="utf-8"),
        "Makefile": (root / "Makefile").read_text(encoding="utf-8"),
        "README.md": (root / "README.md").read_text(encoding="utf-8"),
        "CONTRIBUTING.md": (root / "CONTRIBUTING.md").read_text(encoding="utf-8"),
        "docs/user/09-operate/03-production.md": (
            root / "docs/user/09-operate/03-production.md"
        ).read_text(encoding="utf-8"),
        "docs/README.md": (root / "docs/README.md").read_text(encoding="utf-8"),
        "docs/developer/01-architecture/01-overview.md": (
            root / "docs/developer/01-architecture/01-overview.md"
        ).read_text(encoding="utf-8"),
        "pyproject.toml": (root / "pyproject.toml").read_text(encoding="utf-8"),
    }

    banned_strings = [
        "examples.starlette_app.app",
        "examples/postgres/docker-compose.yml",
        "tests/e2e/test_frontend_client.py",
        "tests/integration/test_migrations_postgres.py",
        "make test-dx",
        "make devtools-stop",
        "make lint",
        "make pg-ci",
        "examples.starlette_app.app",
    ]

    for filename, content in files.items():
        for needle in banned_strings:
            assert needle not in content, f"{needle} still present in {filename}"

    assert '"packages/stackemic/tests"' in files["pyproject.toml"]
    assert '"packages/adapters/starlette/tests"' in files["pyproject.toml"]
    assert '"packages/adapters/fastapi/tests"' in files["pyproject.toml"]
    assert '"packages/adapters/fastmcp/tests"' in files["pyproject.toml"]
    assert "USER-GUIDE.md" not in files["docs/README.md"]
    assert "USER-GUIDE.md" not in files["README.md"]
    assert (
        "packages/adapters/starlette/src/runtime/routes.py"
        in files["docs/developer/01-architecture/01-overview.md"]
    )
    assert (
        "packages/adapters/starlette/src/request.py"
        in files["docs/developer/01-architecture/01-overview.md"]
    )
    assert (
        "packages/adapters/starlette/src/response.py"
        in files["docs/developer/01-architecture/01-overview.md"]
    )
    for entrypoint in ("browser.ts", "node.ts", "vite.ts"):
        assert (
            f"packages/clients/typescript/src/{entrypoint}"
            in files["docs/developer/01-architecture/01-overview.md"]
        )
    assert (
        "packages/clients/plugins/tanstack/src/plugin.ts"
        in files["docs/developer/01-architecture/01-overview.md"]
    )
    assert not (root / "packages/stackemic/src/stackemic/adapters/starlette").exists()
    assert not (root / "packages/stackemic/src/stackemic/adapters/base.py").exists()
    assert (root / "packages/adapters/starlette").exists()
    assert (root / "packages/adapters/fastapi").exists()
    assert (root / "packages/adapters/fastmcp").exists()
    assert "packages/stackemic/tests/" in files["docs/developer/01-architecture/01-overview.md"]
    assert (
        "packages/adapters/stackemic" not in files["docs/developer/01-architecture/01-overview.md"]
    )
    assert (
        "packages/adapters/stackemic-starlette"
        not in files["docs/developer/01-architecture/01-overview.md"]
    )
    assert (
        "packages/plugins/stackemic-" not in files["docs/developer/01-architecture/01-overview.md"]
    )
    assert not (root / "tests").exists()
    assert not (root / "USER-GUIDE.md").exists()
    assert ".DEFAULT_GOAL := help" in files["Makefile"]
    assert "test-dx:" not in files["Makefile"]
    assert "devtools-stop:" not in files["Makefile"]
    assert "client-uv:" not in files["Makefile"]
    assert "npm install" not in files["Makefile"]
    assert "bootstrap-clean:" in files["Makefile"]
    assert not (root / "scripts/pg_ci.sh").exists()
    assert (root / ".github/workflows/benchmarks.yml").exists()
    assert (root / ".github/workflows/warnings.yml").exists()
