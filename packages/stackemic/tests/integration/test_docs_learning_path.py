from __future__ import annotations

import json
import os
import re
import runpy
import subprocess
import sys
import textwrap
import tomllib
from pathlib import Path

import pytest
from stackemic.runtime.application_service.file_exports import (
    ADAPTER_APPLICATION_EXPORT_VALUE,
    APPLICATION_EXPORT_VALUE,
)

ROOT = Path(__file__).resolve().parents[4]
pytestmark = pytest.mark.integration


def _python_blocks(path: Path) -> list[str]:
    return re.findall(
        r"(?ms)^(?:```|~~~)python(?:[ \t]+[^\n]*)?[ \t]*\n(.*?)(?:^```|^~~~)$",
        path.read_text(encoding="utf-8"),
    )


def _application_block(blocks: list[str], marker: str) -> str:
    """The complete application of a page that contains ``marker``."""
    matches = [block for block in blocks if marker in block and "api = Stackemic(" in block]
    assert len(matches) == 1, f"expected one application with {marker!r}, found {len(matches)}"
    return matches[0]


def _python_block_titles(path: Path) -> list[str]:
    return [
        double_quoted or single_quoted
        for double_quoted, single_quoted in re.findall(
            r"(?m)^(?:```|~~~)python[^\n]*\btitle=(?:\"([^\"]+)\"|'([^']+)')",
            path.read_text(encoding="utf-8"),
        )
    ]


def _guide_python_blocks(path: Path) -> list[str]:
    """Replay public guide modules without routed Skill-only examples."""
    source = re.sub(
        r"(?ms)^<Skill\b[^>]*>.*?^</Skill>\s*\n?",
        "",
        path.read_text(encoding="utf-8"),
    )
    return re.findall(
        r"(?ms)^(?:```|~~~)python(?:[ \t]+[^\n]*)?[ \t]*\n(.*?)(?:^```|^~~~)$",
        source,
    )


def _application_entry_points(path: Path) -> dict[str, dict[str, str]]:
    source = path.read_text(encoding="utf-8")
    match = re.search(
        r'(?ms)^```toml title="pyproject\.toml"\n(.*?)^```$',
        source,
    )
    assert match is not None, f"{path.name}: missing pyproject.toml block"
    parsed = tomllib.loads(match.group(1))
    return parsed["project"]["entry-points"]


# Replay harnesses isolate the flat project from the installed SDK's public
# `mcp` package. This is test infrastructure, not user-facing application code.
_SDK_FIRST_PRELUDE = """\
import sys as _sys
from pathlib import Path as _Path

_project = _Path.cwd().resolve()
_sys.path[:] = [
    entry for entry in _sys.path if entry and _Path(entry).resolve() != _project
]
import mcp  # noqa: E402  the installed MCP SDK keeps the public `mcp` name
_sys.path.insert(0, str(_project))
"""


# A file database gets its tables only from revisions. Each replayed tutorial step writes the
# revision that `alembic revision --autogenerate` writes when the models of `app.py` changed.
_SYNC_REVISIONS = """
import pathlib as _pathlib

if _pathlib.Path("app.py").exists():
    import importlib as _importlib

    import tempfile as _tempfile

    from stackemic.databases.migrations import create_revision as _create_revision
    from stackemic.databases.migrations import database_engine as _database_engine
    from stackemic.databases.migrations import migration_connection as _migration_connection
    from stackemic.databases.migrations import model_differences as _model_differences
    from stackemic.databases.migrations import upgrade_database as _upgrade_database
    from stackemic.runtime.services.schema_management.target import (
        migration_target as _migration_target,
    )

    def _models_differ(_api, _target):
        with _tempfile.TemporaryDirectory() as _scratch:
            _engine = _database_engine(_pathlib.Path(_scratch) / "heads.sqlite3")
            try:
                with _migration_connection(_engine) as _connection:
                    _upgrade_database(_target, _connection, app=_api)
                    return bool(_model_differences(_target, _connection))
            finally:
                _engine.dispose()

    _api = getattr(_importlib.import_module("app"), "api", None)
    if _api is not None:
        _target = _migration_target(_api)
        if _target.database is not None and (
            not _target.has_application_revisions or _models_differ(_api, _target)
        ):
            import contextlib as _contextlib
            import sys as _sys

            # Alembic reports the new revision on stdout; the tutorial commands print JSON there.
            with _contextlib.redirect_stdout(_sys.stderr):
                _create_revision(_target, app=_api, message="tutorial")
"""


def _run_http_stage(project: Path, body: str) -> str:
    harness = (
        _SDK_FIRST_PRELUDE
        + _SYNC_REVISIONS
        + f"""
from pathlib import Path

from stackemic.tooling.testing.helpers import LifespanTestClient
from app import api

assert api.project_root == Path.cwd().resolve()
with LifespanTestClient(api.app, raise_server_exceptions=False) as client:
{textwrap.indent(textwrap.dedent(body).strip(), "    ")}
"""
    )
    environment = os.environ.copy()
    environment["PYTHONPATH"] = os.pathsep.join(
        part
        for part in (
            str(ROOT / "packages/stackemic/src"),
            str(ROOT / "packages/stackemic"),
            str(ROOT / "packages/adapters/cli/src"),
            str(ROOT / "packages/adapters/fastmcp/src"),
            str(ROOT / "packages/adapters/starlette/src"),
            environment.get("PYTHONPATH", ""),
        )
        if part
    )
    cache_root = project / "cache"
    cache_root.mkdir(exist_ok=True)
    environment["STACKEMIC_CACHE_DIR"] = str(cache_root)
    completed = subprocess.run(
        [sys.executable, "-c", harness],
        cwd=project,
        env=environment,
        capture_output=True,
        text=True,
        check=False,
    )
    assert completed.returncode == 0, completed.stderr or completed.stdout
    return completed.stdout


def _run_tutorial_command(project: Path, args: list[str], module: str | None = None) -> str:
    """Run a real subprocess in the tutorial project and return stdout."""

    argv = [sys.executable]
    if module is not None:
        argv += ["-m", module]
    argv += list(args)
    if argv[1:2] == ["-c"]:
        argv[2] = _SDK_FIRST_PRELUDE + _SYNC_REVISIONS + argv[2]
    environment = os.environ.copy()
    environment["PYTHONPATH"] = os.pathsep.join(
        part
        for part in (
            str(ROOT / "packages/stackemic/src"),
            str(ROOT / "packages/adapters/cli/src"),
            str(ROOT / "packages/adapters/fastmcp/src"),
            str(ROOT / "packages/adapters/starlette/src"),
            environment.get("PYTHONPATH", ""),
        )
        if part
    )
    cache_root = project / "cache"
    cache_root.mkdir(exist_ok=True)
    environment["STACKEMIC_CACHE_DIR"] = str(cache_root)
    completed = subprocess.run(
        argv,
        cwd=project,
        env=environment,
        capture_output=True,
        text=True,
        check=False,
    )
    assert completed.returncode == 0, completed.stderr or completed.stdout
    return completed.stdout


def _sync_tutorial_revisions(project: Path, environment: dict[str, str]) -> None:
    """Write the revision of a file-database tutorial project before a reader starts it."""

    completed = subprocess.run(
        [sys.executable, "-c", _SDK_FIRST_PRELUDE + _SYNC_REVISIONS],
        cwd=project,
        env=environment,
        capture_output=True,
        text=True,
        check=False,
    )
    assert completed.returncode == 0, completed.stderr or completed.stdout


def _run_tutorial_cli(project: Path, args: list[str], module: str = "cli") -> str:
    if module in {"cli", "audit_cli"}:
        export = "cli" if module == "cli" else "audit"
        harness = f"""
from typer.testing import CliRunner
from cli import {export}

result = CliRunner().invoke({export}, {args!r})
print(result.stdout, end="")
if result.exception is not None and result.exit_code != 0:
    raise result.exception
raise SystemExit(result.exit_code)
"""
    elif module == "mcp":
        harness = """
import asyncio
import importlib.util
import json
import sys
from pathlib import Path

from app import api

_spec = importlib.util.spec_from_file_location(
    "_tutorial_local_mcp", str(Path("mcp.py").resolve())
)
_local_mcp = importlib.util.module_from_spec(_spec)
sys.modules["_tutorial_local_mcp"] = _local_mcp
_spec.loader.exec_module(_local_mcp)
support = _local_mcp.support
admin = _local_mcp.admin
assert sys.modules.get("mcp") is not _local_mcp
print("SHADOW_FREE=true")

async def main():
    tool_names = [tool.name for tool in await support.list_tools()]
    template_names = [item.name for item in await support.list_resource_templates()]
    prompt_names = [item.name for item in await support.list_prompts()]
    admin_tool_names = [tool.name for tool in await admin.list_tools()]
    print("TOOLS=" + json.dumps(tool_names))
    print("RESOURCE_TEMPLATES=" + json.dumps(template_names))
    print("PROMPTS=" + json.dumps(prompt_names))
    print("ADMIN_TOOLS=" + json.dumps(admin_tool_names))
    async with api.mcp.client("support") as client:
        if "task_summary" in tool_names:
            result = await client.call_tool("task_summary", {})
            print("SUMMARY=" + json.dumps(result.data))
        else:
            result = await client.call_tool(
                "task_post", {"title": "Water the plants"}
            )
            print(json.dumps(result.data))
        task = await client.call_tool("task_read", {"id": 3})
        print("TASK_READ_TOOL=" + json.dumps(task.data))
        prompt = await client.get_prompt("review-task", {"task_id": 3})
        print("REVIEW_PROMPT=" + prompt.messages[0].content.text)

asyncio.run(main())
"""
    else:
        raise ValueError(f"Unsupported tutorial native application module: {module}")
    return _run_tutorial_command(project, ["-c", textwrap.dedent(harness)])


def _frontend_guide_ts_blocks() -> tuple[str, str]:
    """Extract the actual tracker frontend files for compiler and browser checks."""
    guide = ROOT / ".docsdoc/templates/user/02-tutorial/02-frontend.mdx"
    blocks = dict(
        re.findall(
            r'(?ms)^```ts title="([^"]+)"\n(.*?)^```$',
            guide.read_text(encoding="utf-8"),
        )
    )
    return blocks["vite.config.ts"], blocks["src/main.ts"]


def _typecheck_generated_client(project: Path, artifact: dict[str, object]) -> None:
    config, calls = _frontend_guide_ts_blocks()
    assert 'projectKey: "tracker"' in config
    assert "TaskStack.post({" in calls
    assert "TaskStack.get()" in calls
    assert "TaskStack.complete({" in calls
    assert 'from "stackemic"' in calls

    artifact_path = project / "client_artifacts.json"
    declaration_path = project / "stackemic.generated.d.ts"
    consumer_path = project / "consumer.ts"
    tsconfig_path = project / "tsconfig.json"
    artifact_path.write_text(json.dumps(artifact), encoding="utf-8")
    consumer_path.write_text(calls, encoding="utf-8")
    example_files = []
    for subject in (
        "04-basics/02-javascript-client",
        "03-guides/03-react-query",
        "03-guides/05-client-requests",
    ):
        source = (ROOT / f".docsdoc/templates/user/{subject}.mdx").read_text(encoding="utf-8")
        for index, (language, code) in enumerate(
            re.findall(r"(?ms)^```(tsx?)(?:[^\n]*)\n(.*?)^```$", source)
        ):
            if 'from "vite"' in code:
                continue
            name = f"{Path(subject).name}-{index}.{language}"
            (project / name).write_text(code, encoding="utf-8")
            example_files.append(name)
    tsconfig_path.write_text(
        json.dumps(
            {
                "compilerOptions": {
                    "baseUrl": str(ROOT / "packages/clients/typescript"),
                    "paths": {
                        "@lunisticai/stackemic/browser": ["dist/browser.d.ts"],
                        "@lunisticai/stackemic-tanstack": ["../plugins/tanstack/dist/index.d.ts"],
                        "@tanstack/react-query": [
                            "../plugins/tanstack/node_modules/@tanstack/react-query/build/modern/index.d.ts"
                        ],
                        "react": ["node_modules/@types/react/index.d.ts"],
                        "react/jsx-runtime": ["node_modules/@types/react/jsx-runtime.d.ts"],
                    },
                    "jsx": "react-jsx",
                    "lib": ["ES2020", "DOM", "DOM.Iterable"],
                    "module": "ESNext",
                    "moduleResolution": "Bundler",
                    "target": "ES2020",
                    "strict": True,
                    "skipLibCheck": False,
                    "noEmit": True,
                    "ignoreDeprecations": "6.0",
                    "types": [],
                },
                "files": ["stackemic.generated.d.ts", "consumer.ts", *example_files],
            }
        ),
        encoding="utf-8",
    )
    node_script = f"""
import {{ readFile, writeFile }} from "node:fs/promises";
import {{ generateStackemicDeclarations }} from {str(ROOT / "packages/clients/typescript/dist/node.js")!r};
import {{ StackemicTanstack }} from {str(ROOT / "packages/clients/plugins/tanstack/dist/index.js")!r};
const artifact = JSON.parse(await readFile({str(artifact_path)!r}, "utf8"));
await writeFile(
  {str(declaration_path)!r},
  generateStackemicDeclarations(artifact, [StackemicTanstack]),
  "utf8",
);
"""
    generated = subprocess.run(
        ["node", "--input-type=module", "-e", node_script],
        cwd=project,
        capture_output=True,
        text=True,
        check=False,
    )
    assert generated.returncode == 0, generated.stderr or generated.stdout

    tsc = ROOT / "packages/clients/typescript/node_modules/.bin/tsc"
    assert tsc.is_file(), f"TypeScript compiler missing: {tsc}"
    checked = subprocess.run(
        [str(tsc), "-p", str(tsconfig_path)],
        cwd=project,
        capture_output=True,
        text=True,
        check=False,
    )
    assert checked.returncode == 0, checked.stderr or checked.stdout


def test_tutorial_nested_service_failure_rolls_back_staged_user(tmp_path: Path) -> None:
    source = (ROOT / ".docsdoc/templates/developer/00-overview/02-agent-entry.mdx").read_text(
        encoding="utf-8"
    )
    code = re.search(r"(?ms)^```python\s*\n(.*?)^```$", source)
    assert code is not None
    script = tmp_path / "central_skill_example.py"
    script.write_text(code.group(1), encoding="utf-8")
    (tmp_path / "pyproject.toml").write_text(
        '[project]\nname = "docs-tutorial"\nversion = "0.0.0"\n',
        encoding="utf-8",
    )
    old_cwd = Path.cwd()
    os.chdir(tmp_path)
    try:
        namespace = runpy.run_path(str(script), run_name="__central_skill_example__")
        app = namespace["api"]
        user = namespace["User"]
        assert app.project_root == tmp_path.resolve()
        from stackemic.tooling.testing.helpers import LifespanTestClient, write_initial_revision

        write_initial_revision(app)

        def fail(_email: str) -> None:
            raise RuntimeError("notification unavailable")

        app.ctx["notifications"].send_user_created = fail
        with LifespanTestClient(app.app, raise_server_exceptions=False) as client:
            response = client.post(
                "/api/users/register",
                json={
                    "name": "Ada",
                    "email": "ada@example.com",
                    "display_name": "Ada",
                },
            )
            assert response.status_code == 500
            assert app.stack(user).get(email="ada@example.com") == []
    finally:
        os.chdir(old_cwd)


def test_vectors_tutorial_example_writes_searches_and_reconciles(tmp_path: Path) -> None:
    source = ROOT / ".docsdoc/templates/user/06-capabilities/04-vectors.mdx"
    blocks = _python_blocks(source)
    script = tmp_path / "vectors_example.py"
    script.write_text(
        _application_block(blocks, "class DocumentChunk(VectorModel)"), encoding="utf-8"
    )
    (tmp_path / "pyproject.toml").write_text(
        '[project]\nname = "docs-vectors"\nversion = "0.0.0"\n',
        encoding="utf-8",
    )

    harness = f"""
import contextlib
import io
import json
import runpy
from pathlib import Path

from stackemic.tooling.testing.helpers import LifespanTestClient, write_initial_revision

namespace = runpy.run_path({str(script)!r}, run_name="__vectors_example__")
app = namespace["api"]
document = namespace["Document"]
assert app.project_root == Path.cwd().resolve()
with contextlib.redirect_stdout(io.StringIO()):
    write_initial_revision(app)
with LifespanTestClient(app.app):
    stack = app.stack(document)
    created = stack.add_document(title="guide")
    first_index = stack.document_chunk_index(
        id="guide",
        document_id=created["id"],
        source_id="guide",
        workspace_id="catalog",
        revision="r1",
        text="guide",
        vector=[1.0, 0.0, 0.0],
    )
    stale_index = stack.document_chunk_index(
        id="stale",
        document_id=created["id"],
        source_id="stale",
        workspace_id="catalog",
        revision="r1",
        text="stale",
        vector=[0.0, 1.0, 0.0],
    )
    results = stack.search(query_vector=[1.0, 0.0, 0.0], limit=10)
    receipt = stack.reconcile(revision="r2")
print(json.dumps({{
    "indexed": created["indexed"],
    "first_index": first_index,
    "stale_index": stale_index,
    "source_id": results.results[0].metadata["source_id"],
    "score_kind": results.results[0].score_kind,
    "revision": receipt.revision,
    "deleted": receipt.deleted,
}}))
"""
    environment = os.environ.copy()
    environment["PYTHONPATH"] = os.pathsep.join(
        part
        for part in (
            str(ROOT / "packages/stackemic/src"),
            str(ROOT / "packages/stackemic"),
            environment.get("PYTHONPATH", ""),
        )
        if part
    )
    completed = subprocess.run(
        [sys.executable, "-c", harness],
        cwd=tmp_path,
        env=environment,
        capture_output=True,
        text=True,
        check=False,
    )
    assert completed.returncode == 0, completed.stderr or completed.stdout
    assert json.loads(completed.stdout) == {
        "indexed": False,
        "first_index": {"id": "guide", "source_id": "guide"},
        "stale_index": {"id": "stale", "source_id": "stale"},
        "source_id": "guide",
        "score_kind": "cosine_similarity",
        "revision": "r2",
        "deleted": 2,
    }


def test_vectors_embedded_columns_example_boots_and_indexes_a_row(tmp_path: Path) -> None:
    source = ROOT / ".docsdoc/templates/user/06-capabilities/04-vectors.mdx"
    blocks = _python_blocks(source)
    script = tmp_path / "embedded_example.py"
    script.write_text(_application_block(blocks, "Embedded("), encoding="utf-8")
    (tmp_path / "pyproject.toml").write_text(
        '[project]\nname = "docs-embedded"\nversion = "0.0.0"\n',
        encoding="utf-8",
    )

    harness = f"""
import contextlib
import io
import json
import runpy
import time
from pathlib import Path

from sqlalchemy import text
from stackemic.tooling.testing.helpers import LifespanTestClient, write_initial_revision

namespace = runpy.run_path({str(script)!r}, run_name="__embedded_example__")
app = namespace["api"]
document = namespace["Document"]
assert app.project_root == Path.cwd().resolve()
with contextlib.redirect_stdout(io.StringIO()):
    write_initial_revision(app)
with LifespanTestClient(app.app):
    stack = app.stack(document)
    created = stack.add_document(title="guide", body="how to index rows")
    def states():
        with app.database_runtime.session_local() as session:
            return session.execute(text("select state from _stackemic_jobs")).scalars().all()

    deadline = time.monotonic() + 15
    while set(states()) != {{"succeeded"}} and time.monotonic() < deadline:
        time.sleep(0.1)
    matches = stack.search(query="guide")
print(json.dumps({{"id": created["id"], "states": states(), "matches": [match["id"] for match in matches]}}))
"""
    environment = os.environ.copy()
    environment["PYTHONPATH"] = os.pathsep.join(
        part
        for part in (
            str(ROOT / "packages/stackemic/src"),
            str(ROOT / "packages/stackemic"),
            environment.get("PYTHONPATH", ""),
        )
        if part
    )
    completed = subprocess.run(
        [sys.executable, "-c", harness],
        cwd=tmp_path,
        env=environment,
        capture_output=True,
        text=True,
        check=False,
    )
    assert completed.returncode == 0, completed.stderr or completed.stdout
    result = json.loads(completed.stdout)
    assert result["states"] == ["succeeded"]
    assert result["matches"] == [result["id"]]


def test_security_tutorial_jwt_example_denies_and_allows_roles(tmp_path: Path) -> None:
    source = ROOT / ".docsdoc/templates/user/09-operate/02-security.mdx"
    blocks = _python_blocks(source)
    assert len(blocks) >= 2
    (tmp_path / "app.py").write_text(blocks[0], encoding="utf-8")
    seed_path = tmp_path / "seed_local_users.py"
    seed_path.write_text(blocks[1], encoding="utf-8")
    (tmp_path / "pyproject.toml").write_text(
        '[project]\nname = "docs-security"\nversion = "0.0.0"\n',
        encoding="utf-8",
    )

    environment = os.environ.copy()
    environment["PYTHONPATH"] = os.pathsep.join(
        part
        for part in (
            str(ROOT / "packages/stackemic/src"),
            str(ROOT / "packages/stackemic"),
            environment.get("PYTHONPATH", ""),
        )
        if part
    )
    environment["STACKEMIC_CACHE_DIR"] = str(tmp_path / "cache")
    bootstrap = (
        _SDK_FIRST_PRELUDE
        + _SYNC_REVISIONS
        + """
from pathlib import Path

from app import api
from stackemic.tooling.testing.helpers import LifespanTestClient

assert api.project_root == Path.cwd().resolve()
with LifespanTestClient(api.app):
    pass
"""
    )
    completed = subprocess.run(
        [sys.executable, "-c", bootstrap],
        cwd=tmp_path,
        env=environment,
        capture_output=True,
        text=True,
        check=False,
    )
    assert completed.returncode == 0, completed.stderr or completed.stdout

    seeded = subprocess.run(
        [sys.executable, str(seed_path.name)],
        cwd=tmp_path,
        env=environment,
        capture_output=True,
        text=True,
        check=False,
    )
    assert seeded.returncode == 0, seeded.stderr or seeded.stdout
    assert "export MEMBER_TOKEN=" in seeded.stdout
    assert "export ADMIN_TOKEN=" in seeded.stdout
    (tmp_path / ".local-auth.env").write_text(seeded.stdout, encoding="utf-8")

    requests = """
import shlex
from pathlib import Path

from app import api
from stackemic.tooling.testing.helpers import LifespanTestClient

tokens = {}
for line in Path(".local-auth.env").read_text(encoding="utf-8").splitlines():
    if line.startswith("export "):
        key, value = line.removeprefix("export ").split("=", 1)
        tokens[key] = shlex.split(value)[0]
assert set(tokens) == {"MEMBER_TOKEN", "ADMIN_TOKEN"}
assert api.project_root == Path.cwd().resolve()
with LifespanTestClient(api.app, raise_server_exceptions=False) as client:
    responses = [
        client.get("/api/items/admin"),
        client.get("/api/items/admin", headers={"Authorization": "Bearer not-a-jwt"}),
        client.get("/api/items/admin", headers={"Authorization": f"Bearer {tokens['MEMBER_TOKEN']}"}),
        client.get("/api/items/admin", headers={"Authorization": f"Bearer {tokens['ADMIN_TOKEN']}"}),
    ]
assert [response.status_code for response in responses] == [403, 403, 403, 200]
assert responses[-1].json() == {"ok": True}
"""
    completed = subprocess.run(
        [sys.executable, "-c", requests],
        cwd=tmp_path,
        env=environment,
        capture_output=True,
        text=True,
        check=False,
    )
    assert completed.returncode == 0, completed.stderr or completed.stdout


def test_testing_guide_consumer_file_runs_from_project_root(tmp_path: Path) -> None:
    source = ROOT / ".docsdoc/templates/user/09-operate/01-testing.mdx"
    blocks = _python_blocks(source)
    assert len(blocks) == 1
    tests_dir = tmp_path / "tests"
    tests_dir.mkdir()
    (tests_dir / "test_users.py").write_text(blocks[0], encoding="utf-8")
    (tmp_path / "pyproject.toml").write_text(
        '[project]\nname = "docs-testing"\nversion = "0.0.0"\n', encoding="utf-8"
    )
    environment = os.environ.copy()
    environment["PYTHONPATH"] = os.pathsep.join(
        part
        for part in (
            str(ROOT / "packages/stackemic/src"),
            str(ROOT / "packages/stackemic"),
            environment.get("PYTHONPATH", ""),
        )
        if part
    )
    completed = subprocess.run(
        [sys.executable, "-m", "pytest", "-q", "tests/test_users.py"],
        cwd=tmp_path,
        env=environment,
        capture_output=True,
        text=True,
        check=False,
    )
    assert completed.returncode == 0, completed.stderr or completed.stdout
    assert "2 passed" in completed.stdout


def test_adapters_guide_declares_module_local_cli_commands() -> None:
    path = ROOT / ".docsdoc/templates/user/10-reference/14-adapter-outputs.mdx"
    source = path.read_text(encoding="utf-8")
    blocks = dict(re.findall(r'(?ms)^```python title="([^"]+)"\n(.*?)^```$', source))
    assert "from settings import configure, show" in blocks["cli.py"]
    assert '"show": {"handler": show, "read_only": True}' in blocks["cli.py"]
    assert "TyperAdapter()" in blocks["app.py"]
    assert "def configure(value: str)" in blocks["settings.py"]
    assert "do not\nbecome Stack endpoints, HTTP routes, or MCP tools" in source
    tutorial = (ROOT / ".docsdoc/templates/user/02-tutorial/03-cli.mdx").read_text(encoding="utf-8")
    assert "complete module-local example" in tutorial


def test_adapters_reference_shared_model_binds_secondary_mcp_server(
    tmp_path: Path,
) -> None:
    source = ROOT / ".docsdoc/templates/user/10-reference/14-adapter-outputs.mdx"
    blocks = _python_blocks(source)
    assert blocks
    shared = blocks[0]
    marker = "\n\napi = Stackemic("
    assert marker in shared
    shared_model = shared.split(marker, 1)[0]
    secondary = next(block for block in blocks if "api.fastmcp.server" in block)
    # Keep execution isolated from repository schema verification. The docs
    # example uses a file database for copy-paste use; memory database keeps
    # this subprocess focused on adapter registration and invocation.
    secondary = secondary.replace('database=SQLite("app.db")', 'database=SQLite(":memory:")')
    script = tmp_path / "adapters_example.py"
    script.write_text(shared_model + "\n\n" + secondary, encoding="utf-8")
    (tmp_path / "pyproject.toml").write_text(
        '[project]\nname = "docs-adapters"\nversion = "0.0.0"\n',
        encoding="utf-8",
    )

    harness = f"""
import json
import runpy

namespace = runpy.run_path({str(script)!r}, run_name="__adapters_example__")
api = namespace["api"]
assert api.mcp.names() == ("default",)
server = api.outputs["fastmcp"].target.servers["default"]
assert any(key.startswith("tool:user_list") for key in server._local_provider._components)
print(json.dumps({{"server": "default", "tool": "user_list"}}))
"""
    environment = os.environ.copy()
    environment["PYTHONPATH"] = os.pathsep.join(
        part
        for part in (
            str(ROOT / "packages/stackemic/src"),
            str(ROOT / "packages/stackemic"),
            environment.get("PYTHONPATH", ""),
        )
        if part
    )
    environment["STACKEMIC_CACHE_DIR"] = str(tmp_path / "cache")
    completed = subprocess.run(
        [sys.executable, "-c", harness],
        cwd=tmp_path,
        env=environment,
        capture_output=True,
        text=True,
        check=False,
    )
    assert completed.returncode == 0, completed.stderr or completed.stdout
    assert json.loads(completed.stdout) == {"server": "default", "tool": "user_list"}


def test_integrations_guide_modules_publish_one_graph(tmp_path: Path) -> None:
    """The publish guide's app.py, mcp.py, and cli.py run as a reader runs them."""
    source = ROOT / ".docsdoc/templates/user/03-guides/02-publish-endpoints.mdx"
    titles = _python_block_titles(source)
    blocks = dict(zip(titles, _python_blocks(source), strict=True))
    assert titles == ["app.py", "mcp.py", "cli.py"]
    assert blocks["mcp.py"].startswith("from app import api\n")
    assert blocks["cli.py"].startswith("from app import api\n")
    text = source.read_text(encoding="utf-8")
    assert '[project.entry-points."stackemic.adapter-applications"]' in text
    assert "stackemic init" in text and "--adapters cli fastmcp" in text
    table = text.split("## Choose a caller surface", 1)[1].split("\n## ", 1)[0]
    for page in ("01-starlette", "03-fastmcp", "04-typer", "05-swagger", "06-webmcp"):
        assert f"<templates.user.08-adapters.{page} />" in table, page

    pyproject = '[project]\nname = "integration-demo"\nversion = "0.0.0"\n'
    environment = os.environ.copy()
    environment["PYTHONPATH"] = os.pathsep.join(
        part
        for part in (
            str(ROOT / "packages/stackemic/src"),
            str(ROOT / "packages/stackemic"),
            environment.get("PYTHONPATH", ""),
        )
        if part
    )
    fastmcp = Path(sys.executable).with_name("fastmcp")

    project = tmp_path / "project"
    project.mkdir()
    (project / "pyproject.toml").write_text(pyproject, encoding="utf-8")
    for name in ("app.py", "mcp.py", "cli.py"):
        (project / name).write_text(blocks[name], encoding="utf-8")

    _sync_tutorial_revisions(project, environment)
    listed = subprocess.run(
        [str(fastmcp), "list", "mcp.py", "--json"],
        cwd=project,
        env=environment,
        capture_output=True,
        text=True,
        check=False,
    )
    assert listed.returncode == 0, listed.stderr or listed.stdout
    tools = {tool["name"]: tool for tool in json.loads(listed.stdout)["tools"]}
    assert set(tools) == {"user_get", "user_add"}
    assert tools["user_add"]["description"] == "Create one user."

    called = subprocess.run(
        [str(fastmcp), "call", "mcp.py", "user_add", "name=Ada", "--json"],
        cwd=project,
        env=environment,
        capture_output=True,
        text=True,
        check=False,
    )
    assert called.returncode == 0, called.stderr or called.stdout
    assert '"name": "Ada"' in called.stdout

    # The CLI module runs in its own directory: next to mcp.py, a plain
    # `import cli` would also let the local mcp.py hide the installed SDK.
    terminal = tmp_path / "terminal"
    terminal.mkdir()
    (terminal / "pyproject.toml").write_text(pyproject, encoding="utf-8")
    for name in ("app.py", "cli.py"):
        (terminal / name).write_text(blocks[name], encoding="utf-8")
    harness = """
import json
from typer.testing import CliRunner
from cli import cli

runner = CliRunner()
created = runner.invoke(cli, ["user", "create", "-n", "Grace"])
assert created.exit_code == 0, created.output
assert json.loads(created.output)["name"] == "Grace"
listed = runner.invoke(cli, ["user", "get"])
assert [row["name"] for row in json.loads(listed.output)] == ["Grace"]
"""
    _sync_tutorial_revisions(terminal, environment)
    completed = subprocess.run(
        [sys.executable, "-c", harness],
        cwd=terminal,
        env=environment,
        capture_output=True,
        text=True,
        check=False,
    )
    assert completed.returncode == 0, completed.stderr or completed.stdout


def test_mcp_first_local_run_example_executes_native_client(tmp_path: Path) -> None:
    source = ROOT / ".docsdoc/templates/user/08-adapters/03-fastmcp.mdx"
    blocks = _python_blocks(source)
    assert blocks
    (tmp_path / "app.py").write_text(blocks[0], encoding="utf-8")
    (tmp_path / "pyproject.toml").write_text(
        '[project]\nname = "docs-mcp-local"\nversion = "0.0.0"\n',
        encoding="utf-8",
    )
    environment = os.environ.copy()
    environment["PYTHONPATH"] = os.pathsep.join(
        part
        for part in (
            str(ROOT / "packages/stackemic/src"),
            str(ROOT / "packages/stackemic"),
            environment.get("PYTHONPATH", ""),
        )
        if part
    )
    environment["STACKEMIC_CACHE_DIR"] = str(tmp_path / "cache")
    _sync_tutorial_revisions(tmp_path, environment)
    completed = subprocess.run(
        [sys.executable, "app.py"],
        cwd=tmp_path,
        env=environment,
        capture_output=True,
        text=True,
        check=False,
    )
    assert completed.returncode == 0, completed.stderr or completed.stdout
    assert "user_create" in completed.stdout
    assert "'name': 'Ada'" in completed.stdout


# ---------------------------------------------------------------------------
# Continuous tracker-tutorial replay, driven by the chapter templates.
#
# The chapter templates in .docsdoc/templates/user/02-tutorial/ contain
# only complete-file Python blocks. This test extracts those blocks, enforces
# the per-chapter block plan, and replays the track against the real public
# surfaces: HTTP through LifespanTestClient, the CLI through a real
# `python -m cli` subprocess, and MCP through the real FastMCP in-process
# client. Public MCP instructions use FastMCP commands rather than teaching
# private import or module-isolation machinery. The observed shapes match
# test_project_tracker_tutorial_path.py,
# the committed chapter-checkpoint regression.
# ---------------------------------------------------------------------------

TUTORIAL_CHAPTERS = (
    "01-first-app.mdx",
    "03-cli.mdx",
    "04-mcp.mdx",
    "05-project-task-hybrid.mdx",
    "06-task-comments.mdx",
    "07-shared-report-service.mdx",
    "08-reporting-orbit.mdx",
    "09-plugins.mdx",
)

# chapter template -> ((target file, python-block index), ...)
TRACKER_BLOCK_PLAN = {
    "01-first-app.mdx": (("app.py", 0),),
    "03-cli.mdx": (("cli.py", 0), ("cli.py", 1)),
    "04-mcp.mdx": (
        ("mcp.py", 0),
        ("app.py", 1),
        ("mcp.py", 2),
    ),
    "05-project-task-hybrid.mdx": (
        ("app.py", 0),
        ("cli.py", 1),
        ("mcp.py", 2),
    ),
    "06-task-comments.mdx": (("app.py", 0),),
    "07-shared-report-service.mdx": (("app.py", 0),),
    "08-reporting-orbit.mdx": (("app.py", 0),),
    "09-plugins.mdx": (("plugins.py", 0), ("app.py", 1)),
}

_PLUGIN_ENABLED_REGISTRATION = "    plugins=[TaskTools()],\n"
_PLUGIN_DISABLED_REGISTRATION = "    plugins=[TaskTools()], disabled_plugins=[TaskTools()],\n"


def _chapter_files(chapter: str) -> dict[str, str]:
    path = ROOT / ".docsdoc/templates/user/02-tutorial" / chapter
    blocks = _python_blocks(path)
    plan = TRACKER_BLOCK_PLAN[chapter]
    assert len(blocks) == len(plan), (
        f"{chapter}: expected {len(plan)} python blocks, found {len(blocks)}"
    )
    expected_titles = [filename for filename, _ in plan]
    assert _python_block_titles(path) == expected_titles, (
        f"{chapter}: expected code titles {expected_titles!r}"
    )
    return {filename: blocks[index] for filename, index in plan}


def _write_chapter(project: Path, chapter: str) -> None:
    for name, source in _chapter_files(chapter).items():
        (project / name).write_text(source, encoding="utf-8")
    if not (project / "pyproject.toml").exists():
        (project / "pyproject.toml").write_text(
            '[project]\nname = "tracker-tutorial"\nversion = "0.0.0"\n',
            encoding="utf-8",
        )


def test_tracker_tutorial_teaches_inheritance_before_overrides() -> None:
    root = ROOT / ".docsdoc/templates/user/02-tutorial"
    first = _python_blocks(root / "01-first-app.mdx")[0]
    cli = _python_blocks(root / "03-cli.mdx")
    mcp = _python_blocks(root / "04-mcp.mdx")

    assert 'doc="Short title identifying the task."' in first
    assert "Args:\n            done: Filter tasks by completion state." in first
    assert "Manage saved tracker tasks." in first
    first_chapter = (ROOT / ".docsdoc/templates/user/02-tutorial/01-first-app.mdx").read_text(
        encoding="utf-8"
    )
    assert "## Anatomy of this stack" in first_chapter
    assert "class-level documentation" in first_chapter
    assert "its help inherits the class summary" in first_chapter
    assert "`Stackemic(..., stacks=[Task])`" in first_chapter
    assert "cli = api.typer.application()" in cli[0]
    assert '"help": "List open tasks."' not in cli[1]
    assert '"summary": "List open tasks."' in cli[1]
    assert 'groups={"task": {"help": "Work with tracker tasks."}}' not in cli[1]
    assert 'groups={"task": {"help": "Inspect tracker data."}}' in cli[1]
    assert "endpoints=" not in cli[0]
    assert "mcp = api.fastmcp.server()" in mcp[0]
    assert "endpoints=" not in mcp[0]
    assert 'doc="Short title identifying the task."' in mcp[1]
    assert "Args:\n            done: Filter tasks by completion state." in mcp[1]
    assert "Manage saved tracker tasks." in mcp[1]
    assert '"title": "' not in mcp[2]
    assert '"name": "' not in mcp[2]
    assert '"Task.post":' not in mcp[2]
    assert '"Task.get":' not in mcp[2]
    hybrid_mcp = _chapter_files("05-project-task-hybrid.mdx")["mcp.py"]
    assert '"title": "' not in hybrid_mcp
    assert '"name": "' not in hybrid_mcp
    assert '"Task.post":' not in hybrid_mcp
    assert '"Task.get":' not in hybrid_mcp
    hybrid_cli = _chapter_files("05-project-task-hybrid.mdx")["cli.py"]
    assert '"help": "List open tasks."' not in hybrid_cli
    assert '"summary": "List open tasks."' in hybrid_cli
    assert 'groups={"task": {"help": "Work with tracker tasks."}}' not in hybrid_cli
    reference = (
        ROOT / ".docsdoc/templates/user/10-reference/13-endpoint-projections.mdx"
    ).read_text(encoding="utf-8")
    assert "optional FastMCP display label" in reference
    assert "defaults to `None`" in reference
    assert "Endpoint-level `help` is not accepted" in reference
    assert "StackSpec.doc" in reference
    basics = (ROOT / ".docsdoc/templates/user/04-basics/01-models-and-fields.mdx").read_text(
        encoding="utf-8"
    )
    assert "## Anatomy of a model-backed stack" in basics
    assert "generated client stack catalog" in basics
    assert "top-level CLI group" in basics
    for chapter in TUTORIAL_CHAPTERS[3:]:
        app = _chapter_files(chapter)["app.py"]
        assert "Coordinate tracker projects and tasks." in app
        assert 'doc="Short title identifying the task."' in app
        assert "Args:\n            done: Filter tasks by completion state." in app
        assert "Args:\n            project_name (str): Name of the project" in app


def test_stack_basics_example_exposes_only_authored_operations(tmp_path: Path) -> None:
    source = ROOT / ".docsdoc/templates/user/04-basics/00-stacks.mdx"
    blocks = _guide_python_blocks(source)
    assert len(blocks) == 1
    (tmp_path / "app.py").write_text(blocks[0], encoding="utf-8")
    # Keep project discovery local even when pytest's base directory is in a checkout.
    (tmp_path / "pyproject.toml").write_text(
        '[project]\nname = "stack-basics-example"\nversion = "0.0.0"\n',
        encoding="utf-8",
    )
    _run_http_stage(
        tmp_path,
        """
        response = client.post("/api/tasks", json={"title": "Read the guide"})
        assert response.status_code == 201, response.text
        task = response.json()
        assert task["title"] == "Read the guide"
        assert isinstance(task["id"], int)
        response = client.get("/api/tasks")
        assert response.status_code == 200, response.text
        assert response.json() == [task]
        assert client.delete("/api/tasks").status_code == 405
        """,
    )


def _titled_python_blocks(path: Path, title: str) -> list[str]:
    return re.findall(
        rf'(?ms)^(?:```|~~~)python[^\n]*\btitle="{re.escape(title)}"[^\n]*\n(.*?)(?:^```|^~~~)$',
        path.read_text(encoding="utf-8"),
    )


def test_adapter_pages_replay_cli_and_mcp_customization(tmp_path: Path) -> None:
    _write_chapter(tmp_path, "01-first-app.mdx")
    adapters = ROOT / ".docsdoc/templates/user/08-adapters"
    # The run_in example needs an application with a node network.
    cli_blocks = [
        block
        for block in _titled_python_blocks(adapters / "04-typer.mdx", "cli.py")
        if '"run_in"' not in block
    ]
    mcp_blocks = _titled_python_blocks(adapters / "03-fastmcp.mdx", "mcp.py")
    prompt = re.search(
        r"(?ms)^## Add a native prompt\n.*?^```python\n(.*?)^```$",
        (adapters / "03-fastmcp.mdx").read_text(encoding="utf-8"),
    )
    assert len(cli_blocks) == 6
    assert len(mcp_blocks) == 4  # selection, rename, resource, tool plus resource
    assert prompt is not None

    for index, source in enumerate(cli_blocks):
        (tmp_path / "cli.py").write_text(source, encoding="utf-8")
        if index == 0:
            help_output = _run_tutorial_cli(tmp_path, ["task", "--help"])
            assert "post" in help_output and "get" in help_output
            assert "complete" not in help_output
        elif index == 1:
            help_output = _run_tutorial_cli(tmp_path, ["task", "--help"])
            assert all(name in help_output for name in ("add", "get", "complete"))
        elif index == 2:
            assert "-t" in _run_tutorial_cli(tmp_path, ["task", "add", "--help"])
        elif index == 3:
            assert "--done" not in _run_tutorial_cli(tmp_path, ["task", "open", "--help"])
        elif index == 4:
            _run_tutorial_command(
                tmp_path,
                ["-c", "from cli import cli; assert cli.info.name == 'taskctl'"],
            )
        else:
            assert "complete" in _run_tutorial_cli(tmp_path, ["task", "--help"])
            _run_tutorial_command(
                tmp_path,
                [
                    "-c",
                    "from cli import audit; from typer.testing import CliRunner; "
                    "result = CliRunner().invoke(audit, ['task', '--help']); "
                    "assert result.exit_code == 0; "
                    "assert 'get' in result.stdout and 'post' not in result.stdout",
                ],
            )

    for index, source in enumerate(mcp_blocks):
        (tmp_path / "mcp.py").write_text(source, encoding="utf-8")
        harness = """
import asyncio
import importlib.util
import sys
from pathlib import Path
from app import api

spec = importlib.util.spec_from_file_location("_guide_local_mcp", Path("mcp.py").resolve())
module = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = module
spec.loader.exec_module(module)

async def check():
    if hasattr(module, "mcp"):
        tools = {tool.name for tool in await module.mcp.list_tools()}
        if INDEX == 0:
            assert tools == {"task_post", "task_get"}
        elif INDEX == 1:
            assert tools == {"tasks_create", "task_get", "task_complete"}
        else:
            assert tools == ({"task_post"} if INDEX == 2 else {"task_get"})
            resources = await module.mcp.list_resources()
            assert any(str(resource.uri) == "tracker://tasks" for resource in resources)

asyncio.run(check())
"""
        _run_tutorial_command(tmp_path, ["-c", harness.replace("INDEX", str(index))])

    resource_source = mcp_blocks[2] + "\n" + prompt.group(1)
    (tmp_path / "mcp.py").write_text(resource_source, encoding="utf-8")
    _run_tutorial_command(
        tmp_path,
        [
            "-c",
            "import asyncio, importlib.util, sys; from pathlib import Path; "
            "spec = importlib.util.spec_from_file_location('_guide_prompt', Path('mcp.py').resolve()); "
            "module = importlib.util.module_from_spec(spec); sys.modules[spec.name] = module; "
            "spec.loader.exec_module(module); "
            "assert 'review-tasks' in [prompt.name for prompt in asyncio.run(module.mcp.list_prompts())]",
        ],
    )


def test_cli_and_mcp_skill_examples_replay_first_tutorial_checkpoint(tmp_path: Path) -> None:
    _write_chapter(tmp_path, "01-first-app.mdx")
    skill_root = ROOT / ".agents/skills"
    cli_source = _python_blocks(skill_root / "stackemic-cli/SKILL.md")[0]
    mcp_source = _python_blocks(skill_root / "stackemic-mcp/SKILL.md")[0]

    (tmp_path / "cli.py").write_text(cli_source, encoding="utf-8")
    assert "--title" in _run_tutorial_cli(tmp_path, ["task", "post", "--help"])
    assert "get" in _run_tutorial_cli(tmp_path, ["task", "--help"])

    (tmp_path / "mcp.py").write_text(mcp_source, encoding="utf-8")
    _run_tutorial_command(
        tmp_path,
        [
            "-c",
            "import asyncio, importlib.util, sys; from pathlib import Path; "
            "spec = importlib.util.spec_from_file_location('_skill_mcp', Path('mcp.py').resolve()); "
            "module = importlib.util.module_from_spec(spec); sys.modules[spec.name] = module; "
            "spec.loader.exec_module(module); "
            "tools = asyncio.run(module.mcp.list_tools()); "
            "resources = asyncio.run(module.mcp.list_resources()); "
            "assert {tool.name for tool in tools} == {'task_post', 'task_get'}; "
            "assert [str(item.uri) for item in resources] == []",
        ],
    )


def test_tracker_tutorial_uses_persistent_runtime_for_http_surface() -> None:
    tutorial_root = ROOT / ".docsdoc/templates/user/02-tutorial"
    chapters = {
        name: (tutorial_root / name).read_text(encoding="utf-8") for name in TUTORIAL_CHAPTERS
    }

    assert all("stackemic run app:app" not in text for text in chapters.values())
    first_chapter = chapters["01-first-app.mdx"]
    assert "uv run tracker-serve" in first_chapter
    assert "then add CLI and MCP adapters" not in first_chapter
    assert "FastMCPAdapter(), TyperAdapter()" in first_chapter
    cli_chapter = chapters["03-cli.mdx"]
    for retired_name in ("CLIEndpoint", "CLIHiddenArgument", "param_decls"):
        assert retired_name not in cli_chapter
    assert '"Task.*"' in cli_chapter
    assert 'stacks=["Task"]' not in _chapter_files("03-cli.mdx")["cli.py"]
    assert '"Task.post"' in cli_chapter
    assert '"hidden": True' in cli_chapter
    assert '"flags": ["--title", "-t"]' in cli_chapter
    assert '"positional": True' in cli_chapter
    assert "audit = api.typer.application(" in cli_chapter
    assert "`--help` is generated automatically" in cli_chapter
    assert "`no_args_is_help=True`" in cli_chapter
    assert "bare invocation" in cli_chapter
    cli_entries = _application_entry_points(tutorial_root / "03-cli.mdx")
    assert cli_entries["stackemic.adapter-applications"] == {
        "7-tracker.cli": ADAPTER_APPLICATION_EXPORT_VALUE,
        "7-tracker.cli.audit": ADAPTER_APPLICATION_EXPORT_VALUE,
        "7-tracker.mcp": ADAPTER_APPLICATION_EXPORT_VALUE,
    }
    cli_apps = cli_entries.get("stackemic.apps")
    assert cli_apps is None or cli_apps == {"tracker": APPLICATION_EXPORT_VALUE}
    mcp_chapter = chapters["04-mcp.mdx"]
    for retired_name in (
        "ArgTransform",
        "MCPResourceTemplate",
        "MCPTool",
        "transform_args",
        "exclude_args",
    ):
        assert retired_name not in mcp_chapter
    assert '"Task.*"' in mcp_chapter
    assert 'stacks=["Task"]' not in _chapter_files("04-mcp.mdx")["mcp.py"]
    for chapter in TUTORIAL_CHAPTERS[2:]:
        app = _chapter_files(chapter)["app.py"]
        assert "FastMCPTransport" not in app
        assert "FastMCPAdapter()" in app
    for chapter in TUTORIAL_CHAPTERS[2:4]:
        mcp_export = _chapter_files(chapter)["mcp.py"]
        assert 'transports=("in-process", "streamable-http", "stdio")' in mcp_export
        assert '"roles"' not in mcp_export
        assert '"role"' not in mcp_export
        assert '"resource": "tracker://tasks/{id}"' not in mcp_export
        assert '"Task.read"' not in mcp_export
    assert '"resource": "tracker://tasks/{id}"' not in mcp_chapter
    assert '"uri_template"' not in mcp_chapter
    assert '"enabled": False' in mcp_chapter
    assert "support = api.fastmcp.server(" in mcp_chapter
    assert "admin = api.fastmcp.server(" in mcp_chapter
    assert "@support.prompt" in mcp_chapter
    assert 'title="inspect_support.py"' not in mcp_chapter
    assert "importlib.util" not in mcp_chapter
    assert "sys.path" not in mcp_chapter
    assert "--target task_read" in mcp_chapter
    assert "--input-json '{\"id\":3}'" in mcp_chapter
    assert "--target review-task" in mcp_chapter
    assert "--prompt" in mcp_chapter
    assert "--target task_post" in mcp_chapter
    assert '--input-json \'{"title":"Water the plants"}\'' in mcp_chapter
    assert '--input-json \'{"task_id":"3"}\'' in mcp_chapter
    mcp_entries = _application_entry_points(tutorial_root / "04-mcp.mdx")
    assert mcp_entries["stackemic.adapter-applications"] == {
        "7-tracker.cli": ADAPTER_APPLICATION_EXPORT_VALUE,
        "7-tracker.cli.audit": ADAPTER_APPLICATION_EXPORT_VALUE,
        "7-tracker.mcp.support": ADAPTER_APPLICATION_EXPORT_VALUE,
        "7-tracker.mcp.admin": ADAPTER_APPLICATION_EXPORT_VALUE,
    }
    mcp_apps = mcp_entries.get("stackemic.apps")
    assert mcp_apps is None or mcp_apps == {"tracker": APPLICATION_EXPORT_VALUE}
    for name in TUTORIAL_CHAPTERS[3:]:
        assert "uv run stackemic runtime stop tracker" in chapters[name]


def test_continuous_tracker_tutorial_learning_path(tmp_path: Path) -> None:
    project = tmp_path
    expected_summary = {"total": 3, "done": 1, "open": 2}

    # -- Chapter 1: the Task stack over HTTP; rows survive a restart. --------
    _write_chapter(project, "01-first-app.mdx")
    root_docs = json.loads(
        _run_tutorial_command(
            project,
            [
                "-c",
                "from app import Task; from stackemic.core.contracts.docs import class_doc_payload; "
                "import json; print(json.dumps(class_doc_payload(Task)))",
            ],
        )
    )
    assert root_docs == {
        "summary": "Manage saved tracker tasks.",
        "description": "Owns task records and operations in this application.",
    }
    _run_http_stage(
        project,
        """
        created = client.post("/api/tasks", json={"title": "Buy oat milk"})
        assert created.status_code == 201
        assert created.json()["title"] == "Buy oat milk"
        assert created.json()["done"] is False
        listed = client.get("/api/tasks")
        assert listed.status_code == 200
        assert [row["title"] for row in listed.json()] == ["Buy oat milk"]
        completed = client.post("/api/tasks/complete", json={"id": 1})
        assert completed.status_code == 201
        assert completed.json()["done"] is True
        """,
    )
    _run_http_stage(
        project,
        """
        listed = client.get("/api/tasks")
        assert [row["title"] for row in listed.json()] == ["Buy oat milk"]
        assert listed.json()[0]["done"] is True
        """,
    )

    # -- Chapter 2: first inherit everything, then tailor two CLIs. ---------
    minimal_cli = _python_blocks(ROOT / ".docsdoc/templates/user/02-tutorial/03-cli.mdx")[0]
    (project / "cli.py").write_text(minimal_cli, encoding="utf-8")
    default_root_help = _run_tutorial_cli(project, ["--help"])
    assert "task" in default_root_help
    assert "Manage saved tracker tasks." in default_root_help
    assert "Owns task records and operations in this application." in default_root_help
    assert "Manage saved tracker tasks." in _run_tutorial_cli(project, ["task", "--help"])
    inherited_help = _run_tutorial_cli(project, ["task", "get", "--help"])
    assert "Filter tasks by completion state." in inherited_help
    assert "Omit to" in inherited_help
    assert "include every task." in inherited_help
    _write_chapter(project, "03-cli.mdx")
    help_output = _run_tutorial_cli(project, ["--help"])
    assert "Usage: tracker" in help_output
    assert "task" in help_output
    task_help = _run_tutorial_cli(project, ["task", "--help"])
    assert "Manage saved tracker tasks." in task_help
    assert "List open tasks." in _run_tutorial_cli(project, ["task", "open", "--help"])
    for command in ("add", "open", "finish"):
        assert command in task_help
    open_help = _run_tutorial_cli(project, ["task", "open", "--help"])
    assert "--done" not in open_help
    posted = json.loads(_run_tutorial_cli(project, ["task", "add", "-t", "Book dentist"]))
    assert posted["title"] == "Book dentist"
    assert posted["done"] is False
    listed = json.loads(_run_tutorial_cli(project, ["task", "open"]))
    assert [row["title"] for row in listed] == ["Book dentist"]
    completed = json.loads(_run_tutorial_cli(project, ["task", "finish", "2"]))
    assert completed["done"] is True
    audit_rows = json.loads(_run_tutorial_cli(project, ["task", "all"], module="audit_cli"))
    assert [row["title"] for row in audit_rows] == ["Buy oat milk", "Book dentist"]
    _run_http_stage(
        project,
        """
        listed = client.get("/api/tasks")
        assert [row["done"] for row in listed.json()] == [True, True]
        """,
    )

    # -- Chapter 3: inspect the inherited MCP schema before role overrides. --
    minimal_mcp = _python_blocks(ROOT / ".docsdoc/templates/user/02-tutorial/04-mcp.mdx")[0]
    (project / "mcp.py").write_text(minimal_mcp, encoding="utf-8")
    inherited_schemas = json.loads(
        _run_tutorial_command(
            project,
            [
                "-c",
                """import asyncio, importlib.util, json, sys
from pathlib import Path

spec = importlib.util.spec_from_file_location("_tutorial_minimal_mcp", str(Path("mcp.py").resolve()))
module = importlib.util.module_from_spec(spec)
sys.modules["_tutorial_minimal_mcp"] = module
spec.loader.exec_module(module)

async def main():
    print(json.dumps({tool.name: tool.parameters for tool in await module.mcp.list_tools()}))

asyncio.run(main())
""",
            ],
        )
    )
    assert inherited_schemas["task_post"]["properties"]["title"]["description"] == (
        "Short title identifying the task."
    )
    assert inherited_schemas["task_get"]["properties"]["done"]["description"] == (
        "Filter tasks by completion state. Omit to include every task."
    )

    # -- Chapter 3: support and admin MCP personas over the same rows. -------
    _write_chapter(project, "04-mcp.mdx")
    mcp_output = _run_tutorial_cli(project, [], module="mcp")
    assert "SHADOW_FREE=true" in mcp_output
    assert '"task_post"' in mcp_output
    assert '"task_get"' in mcp_output
    assert '"task_read"' in mcp_output.split("RESOURCE_TEMPLATES=")[0]
    resource_templates = next(
        line for line in mcp_output.splitlines() if line.startswith("RESOURCE_TEMPLATES=")
    )
    assert '"task_read"' not in resource_templates
    assert 'PROMPTS=["review-task"]' in mcp_output
    assert 'ADMIN_TOOLS=["task_complete"]' in mcp_output
    assert '"Water the plants"' in mcp_output
    task_read = next(line for line in mcp_output.splitlines() if line.startswith("TASK_READ_TOOL="))
    assert "Water the plants" in task_read
    review_prompt = next(
        line for line in mcp_output.splitlines() if line.startswith("REVIEW_PROMPT=")
    )
    assert "task_read" in review_prompt
    _run_http_stage(
        project,
        """
        listed = client.get("/api/tasks")
        assert [row["title"] for row in listed.json()] == [
            "Buy oat milk",
            "Book dentist",
            "Water the plants",
        ]
        """,
    )
    cli_listed = json.loads(_run_tutorial_cli(project, ["task", "all"], module="audit_cli"))
    assert len(cli_listed) == 3

    # -- Chapter 4: the announced reset, then the Project+Task hybrid. -------
    (project / "tracker.db").unlink()
    _write_chapter(project, "05-project-task-hybrid.mdx")
    assert "Coordinate tracker projects and tasks." in _run_tutorial_cli(
        project, ["tracker", "--help"]
    )
    assert "Coordinate tracker projects and tasks." in _run_tutorial_cli(
        project, ["task", "--help"]
    )
    hybrid_cli = json.loads(
        _run_tutorial_cli(
            project,
            [
                "tracker",
                "create-with-project",
                "--project-name",
                "Errands",
                "--title",
                "Buy oat milk",
            ],
        )
    )
    assert hybrid_cli["project"] == "Errands"
    assert hybrid_cli["task"]["title"] == "Buy oat milk"
    _run_tutorial_cli(project, ["task", "add", "--project-id", "1", "-t", "Book dentist"])
    completed = json.loads(_run_tutorial_cli(project, ["task", "finish", "2"]))
    assert completed["done"] is True
    _run_http_stage(
        project,
        """
        hybrid = client.post(
            "/api/board/with_project",
            json={"project_name": "Home", "title": "Fix the tap"},
        )
        assert hybrid.status_code == 201
        body = hybrid.json()
        assert body["project"] == "Home"
        assert body["task"]["title"] == "Fix the tap"
        rejected = client.post(
            "/api/board/with_project",
            json={"project_name": "Home", "title": "   "},
        )
        assert rejected.status_code == 422
        assert rejected.json()["detail"]["code"] == "validation_failed"
        tasks = client.get("/api/tasks")
        assert [row["title"] for row in tasks.json()] == [
            "Buy oat milk",
            "Book dentist",
            "Fix the tap",
        ]
        open_tasks = client.get("/api/tasks", params={"done": False})
        assert len(open_tasks.json()) == 2
        """,
    )

    # -- Chapter 5: the additive Comment constellation; no reset. ------------
    _write_chapter(project, "06-task-comments.mdx")
    _run_http_stage(
        project,
        """
        listed = client.get("/api/tasks")
        assert [row["title"] for row in listed.json()] == [
            "Buy oat milk",
            "Book dentist",
            "Fix the tap",
        ]
        first = client.post(
            "/api/tasks_comments/add",
            json={"task_id": 1, "author": "Ada", "body": "Oat version only"},
        )
        assert first.status_code == 201
        second = client.post(
            "/api/tasks_comments/add",
            json={"task_id": 1, "author": "Grace", "body": "Reminder set"},
        )
        assert second.status_code == 201
        comments = client.get("/api/tasks_comments/for_task/1")
        assert comments.status_code == 200
        assert [row["author"] for row in comments.json()] == ["Ada", "Grace"]
        still_listed = client.get("/api/tasks")
        assert [row["title"] for row in still_listed.json()] == [
            "Buy oat milk",
            "Book dentist",
            "Fix the tap",
        ]
        """,
    )

    # -- Chapter 6: one shared report formatter through the app context. -----
    _write_chapter(project, "07-shared-report-service.mdx")
    _run_http_stage(
        project,
        f"""
        response = client.get("/api/tasks/summary")
        assert response.status_code == 200
        assert response.json() == {expected_summary!r}
        """,
    )
    assert json.loads(_run_tutorial_cli(project, ["task", "summary"])) == expected_summary
    mcp_output = _run_tutorial_cli(project, [], module="mcp")
    assert "SHADOW_FREE=true" in mcp_output
    summary_line = next(line for line in mcp_output.splitlines() if line.startswith("SUMMARY="))
    assert json.loads(summary_line.removeprefix("SUMMARY=")) == expected_summary

    # -- Chapter 7: the same formatter inside the resource-free reporting
    #     Orbit; identical answers on every surface, no new tables. ----------
    _write_chapter(project, "08-reporting-orbit.mdx")
    _run_http_stage(
        project,
        f"""
        response = client.get("/api/tasks/summary")
        assert response.status_code == 200
        assert response.json() == {expected_summary!r}
        assert sorted(api.orbits) == ["reporting"]
        assert api.orbits["reporting"].slug == "reporting"
        """,
    )
    assert json.loads(_run_tutorial_cli(project, ["task", "summary"])) == expected_summary
    mcp_output = _run_tutorial_cli(project, [], module="mcp")
    assert "SHADOW_FREE=true" in mcp_output
    summary_line = next(line for line in mcp_output.splitlines() if line.startswith("SUMMARY="))
    assert json.loads(summary_line.removeprefix("SUMMARY=")) == expected_summary
    _run_http_stage(
        project,
        """
        import sqlite3

        tables = [
            row[0]
            for row in sqlite3.connect("tracker.db").execute(
                "SELECT name FROM sqlite_master WHERE type='table' "
                "AND name NOT LIKE '!_stackemic!_%' ESCAPE '!' "
                "AND name NOT LIKE 'sqlite!_%' ESCAPE '!' "
                "AND name != 'alembic_version' ORDER BY name"
            )
        ]
        # Application tables only: the schema version table and SQLite's own tables stay out.
        assert tables == ["projects", "tasks", "tasks_comments"], tables
        """,
    )

    # -- Chapter 8: the plugin-contributed label and its disable switch. -----
    _write_chapter(project, "09-plugins.mdx")
    _run_http_stage(
        project,
        """
        response = client.get("/api/tasks/summary")
        assert response.status_code == 200
        body = response.json()
        assert body["labels"] == [
            "[ ] Buy oat milk",
            "[x] Book dentist",
            "[ ] Fix the tap",
        ]
        """,
    )
    cli_summary = json.loads(_run_tutorial_cli(project, ["task", "summary"]))
    assert cli_summary["labels"] == ["[ ] Buy oat milk", "[x] Book dentist", "[ ] Fix the tap"]

    # Disabled-plugin run: the template's one-line switch, labels fall back.
    app_source = (project / "app.py").read_text(encoding="utf-8")
    assert _PLUGIN_ENABLED_REGISTRATION in app_source
    (project / "app.py").write_text(
        app_source.replace(_PLUGIN_ENABLED_REGISTRATION, _PLUGIN_DISABLED_REGISTRATION),
        encoding="utf-8",
    )
    _run_http_stage(
        project,
        """
        response = client.get("/api/tasks/summary")
        assert response.status_code == 200
        body = response.json()
        assert body["labels"] == ["Buy oat milk", "Book dentist", "Fix the tap"]
        assert body["total"] == 3
        """,
    )


# ---------------------------------------------------------------------------
# Replay the frontend against the exact published chapter 1 application.
# ---------------------------------------------------------------------------


@pytest.fixture(scope="module")
def tracker_frontend(tmp_path_factory: pytest.TempPathFactory) -> tuple[Path, dict[str, object]]:
    tmp_path = tmp_path_factory.mktemp("docs-tracker")
    _write_chapter(tmp_path, "01-first-app.mdx")
    (tmp_path / "pyproject.toml").write_text(
        '[project]\nname = "guide-backend"\nversion = "0.0.0"\n',
        encoding="utf-8",
    )
    output = _run_http_stage(
        tmp_path,
        """
        from pathlib import Path
        import json
        from stackemic.runtime.codegen.catalog.cache import get_project_cache_dir_by_key

        created = client.post(
            "/api/tasks",
            json={"title": "Buy oat milk"},
        )
        assert created.status_code < 300
        completed = client.post("/api/tasks/complete", json={"id": created.json()["id"]})
        assert completed.json()["done"] is True
        cache_dir = get_project_cache_dir_by_key(api.runtime_project_ref.key)
        index = json.loads((cache_dir / "clients.json").read_text(encoding="utf-8"))
        artifact_path = cache_dir / index["clients"][index["default"]]
        assert artifact_path.is_file(), sorted(str(path) for path in cache_dir.glob("*"))
        print("CLIENT_ARTIFACT=" + json.dumps(json.loads(artifact_path.read_text(encoding="utf-8"))))
        """,
    )
    artifact_line = next(
        line for line in output.splitlines() if line.startswith("CLIENT_ARTIFACT=")
    )
    artifact = json.loads(artifact_line.removeprefix("CLIENT_ARTIFACT="))
    assert isinstance(artifact, dict)
    return tmp_path, artifact


def test_frontend_client_guide_calls_typecheck_against_generated_declarations(
    tracker_frontend: tuple[Path, dict[str, object]],
) -> None:
    project, artifact = tracker_frontend
    _typecheck_generated_client(project, artifact)


@pytest.mark.e2e
def test_frontend_client_guide_browser_uses_tracker_backend(
    tracker_frontend: tuple[Path, dict[str, object]],
) -> None:
    tmp_path, artifact = tracker_frontend
    _, calls = _frontend_guide_ts_blocks()
    (tmp_path / "consumer.ts").write_text(calls, encoding="utf-8")
    (tmp_path / "client_artifacts.json").write_text(json.dumps(artifact), encoding="utf-8")
    browser_script = ROOT / "packages/stackemic/tests/integration/helpers/docs_tracker_browser.mjs"
    _run_http_stage(
        tmp_path,
        f"""
        import json
        import subprocess

        process = subprocess.Popen(
            ["node", {str(browser_script)!r}, str(Path.cwd()), {str(ROOT)!r}],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        try:
            for line in process.stdout:
                request = json.loads(line)
                response = client.request(
                    request["method"], request["path"],
                    content=request["body"],
                    headers={{"Content-Type": "application/json"}},
                )
                process.stdin.write(json.dumps({{
                    "id": request["id"], "status": response.status_code,
                    "body": response.text,
                }}) + "\\n")
                process.stdin.flush()
            stderr = process.stderr.read()
            assert process.wait(timeout=60) == 0, stderr
            rows = client.get("/api/tasks").json()
            assert [row["title"] for row in rows] == ["Buy oat milk", "Book dentist"]
            assert all(row["done"] for row in rows)
        finally:
            if process.poll() is None:
                process.kill()
                process.wait()
        """,
    )
