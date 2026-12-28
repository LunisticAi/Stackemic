"""The in-process core must not depend on psutil.

psutil is a native package. Only the persistent application runtime needs it:
process supervision, startup coordination, and migration fencing. Applications
that run Stackemic in process, for example under Pyodide, must load and serve
requests without it. Each test runs in a fresh interpreter so the blocked import
cannot leak into other tests.
"""

from __future__ import annotations

import subprocess
import sys
import textwrap
from pathlib import Path

_BLOCK_PSUTIL = """
import importlib.abc
import sys


class _BlockPsutil(importlib.abc.MetaPathFinder):
    def find_spec(self, fullname, path=None, target=None):
        if fullname == "psutil" or fullname.startswith("psutil."):
            raise ModuleNotFoundError(f"No module named {fullname!r}", name=fullname)
        return None


sys.meta_path.insert(0, _BlockPsutil())
"""


def _run(body: str, *args: str) -> subprocess.CompletedProcess[str]:
    script = _BLOCK_PSUTIL + textwrap.dedent(body)
    return subprocess.run(
        [sys.executable, "-c", script, *args],
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )


def test_public_api_resolves_when_psutil_is_unimportable() -> None:
    completed = _run(
        """
        import stackemic

        for name in stackemic.__all__:
            getattr(stackemic, name)

        assert "psutil" not in sys.modules
        """
    )

    assert completed.returncode == 0, completed.stderr


def test_in_process_app_commits_when_psutil_is_unimportable(tmp_path: Path) -> None:
    completed = _run(
        """
        from pathlib import Path

        from starlette.testclient import TestClient

        from stackemic import GET, POST, BaseModel, Session, Stack, Stackemic
        from stackemic.databases import SQLite
        from stackemic.schema import Integer, Mapped, String, mapped_column
        from stackemic.databases.migrations import create_revision
        from stackemic.runtime.services.schema_management.target import migration_target

        root = Path(sys.argv[1])


        class Item(Stack(BaseModel)):
            __tablename__ = "items"

            id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
            name: Mapped[str] = mapped_column(String(120), nullable=False)

            @POST
            def create(self, name) -> BaseModel:
                item = Item(name=name)
                Session.add(item)
                Session.commit()
                return item

            @GET
            def list_all(self) -> list[BaseModel]:
                return Session.query(Item).all()


        api = Stackemic(
            "psutil-free",
            stacks=[Item],
            database=SQLite(str(root / "app.db")),
            project_root=root,
            mode="dev",
            schema_management={"mode": "bootstrap"},
            policy_defaults={"auth": {"enabled": False}},
        )
        create_revision(migration_target(api), app=api, message="initial schema")
        with TestClient(api.app) as client:
            created = client.post("/items/create", json={"name": "first"})
            assert created.status_code == 201, created.text
            listed = client.get("/items/list_all")
            assert listed.status_code == 200, listed.text
            assert [item["name"] for item in listed.json()] == ["first"], listed.text

        assert "psutil" not in sys.modules
        """,
        str(tmp_path),
    )

    assert completed.returncode == 0, completed.stderr


def test_in_process_schema_failure_reports_remediation_when_psutil_is_unimportable(
    tmp_path: Path,
) -> None:
    completed = _run(
        """
        from pathlib import Path

        from starlette.testclient import TestClient

        from stackemic import BaseModel, SchemaValidationError, Stack, Stackemic
        from stackemic.databases import SQLite
        from stackemic.schema import Integer, Mapped, String, mapped_column

        root = Path(sys.argv[1])


        class Item(Stack(BaseModel)):
            __tablename__ = "items"

            id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
            name: Mapped[str] = mapped_column(String(120), nullable=False)


        try:
            api = Stackemic(
                "psutil-free",
                stacks=[Item],
                database=SQLite(str(root / "missing.db")),
                project_root=root,
                mode="dev",
                schema_management={"mode": "verify"},
                policy_defaults={"auth": {"enabled": False}},
            )
            with TestClient(api.app):
                pass
        except SchemaValidationError:
            pass
        else:
            raise AssertionError("verify mode accepted a missing database")

        assert "psutil" not in sys.modules
        assert "stackemic.runtime.application_service.client" not in sys.modules
        """,
        str(tmp_path),
    )

    assert completed.returncode == 0, completed.stderr


def test_application_service_package_loads_process_control_on_first_use() -> None:
    completed = _run(
        """
        import stackemic.runtime.application_service as application_service
        from stackemic.runtime.application_service.identity import application_runtime_identity
        from stackemic.runtime.application_service.paths import canonical_app_name

        assert canonical_app_name("demo-app") == "demo-app"
        assert callable(application_runtime_identity)
        assert "psutil" not in sys.modules
        assert "stackemic.runtime.application_service.client" not in sys.modules

        try:
            application_service.ApplicationRuntimeClient
        except ModuleNotFoundError as exc:
            assert exc.name == "psutil", exc
        else:
            raise AssertionError("ApplicationRuntimeClient loaded without psutil")
        """
    )

    assert completed.returncode == 0, completed.stderr
