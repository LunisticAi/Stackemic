from __future__ import annotations

import json
import os
import shutil
import subprocess
import uuid
from pathlib import Path

import pytest
from stackemic import GET, BaseModel, Stack, Stackemic
from stackemic.adapters.starlette import StarletteAdapter
from stackemic.adapters.webmcp import WebMCPAdapter
from stackemic.databases import SQLite
from stackemic.paths.cache import cache_root_candidates
from stackemic.runtime.application_service.paths import (
    ISOLATED_RUNTIME_ROOT_ENVIRONMENT_KEY,
    runtime_home,
)

from ._helpers import materialize_runtime_artifacts

pytestmark = [
    pytest.mark.e2e,
    pytest.mark.skipif(os.name != "nt", reason="Windows cache-path parity regression"),
]

_WORKSPACE_ROOT = Path(__file__).resolve().parents[4]
_TYPESCRIPT_ROOT = _WORKSPACE_ROOT / "packages" / "clients" / "typescript"
_WEBMCP_ROOT = _WORKSPACE_ROOT / "packages" / "adapters" / "webmcp" / "client" / "typescript"
_NODE_ENTRY = _TYPESCRIPT_ROOT / "dist" / "node.js"
_VITE_ENTRY = _TYPESCRIPT_ROOT / "node_modules" / "vite" / "bin" / "vite.js"


class CacheParityProbe(Stack(BaseModel)):
    __tablename__ = "cache_parity_probes"

    @GET("probe/{item_id}")
    def probe(self, item_id: str) -> dict[str, str]:
        return {"item_id": item_id}


def _node_default_cache_root(env: dict[str, str]) -> Path:
    script = (
        "import path from 'node:path';"
        f"import {{ getProjectsDirs }} from {json.dumps(_NODE_ENTRY.as_uri())};"
        "console.log(path.dirname(getProjectsDirs()[0]));"
    )
    result = subprocess.run(
        ["node", "--input-type=module", "--eval", script],
        cwd=_TYPESCRIPT_ROOT,
        env=env,
        check=True,
        capture_output=True,
        text=True,
        timeout=30,
    )
    return Path(result.stdout.strip()).resolve()


def test_python_node_and_application_runtime_share_windows_default_cache(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("STACKEMIC_CACHE_DIR", raising=False)
    # The test session gives each test its own runtime folder; this test reads the default.
    monkeypatch.delenv(ISOLATED_RUNTIME_ROOT_ENVIRONMENT_KEY, raising=False)
    env = os.environ.copy()
    env.pop("STACKEMIC_CACHE_DIR", None)

    python_root = cache_root_candidates()[0]
    node_root = _node_default_cache_root(env)
    application_runtime_root = runtime_home("cache-parity-probe").parents[1]

    assert python_root == node_root == application_runtime_root


def test_backend_artifacts_build_through_vite_without_cache_override(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    project_root = tmp_path / "backend"
    frontend_root = tmp_path / "frontend"
    project_root.mkdir()
    frontend_root.mkdir()
    monkeypatch.delenv("STACKEMIC_CACHE_DIR", raising=False)

    project_key = f"windows-default-cache-webmcp-{uuid.uuid4().hex}"
    app = Stackemic(
        project_key,
        stacks=[CacheParityProbe],
        database=SQLite(tmp_path / "cache-parity.sqlite3"),
        mode="dev",
        schema_management={"mode": "bootstrap"},
        prefix="/api",
        project_root=project_root,
        adapters=[StarletteAdapter(), WebMCPAdapter()],
        runtime_tools="dev",
        policy_defaults={"auth": {"enabled": False, "required": False}},
    )

    app.webmcp.surface("public", endpoints=["CacheParityProbe.probe"])
    artifacts_path = materialize_runtime_artifacts(app)
    assert artifacts_path.is_file()
    assert cache_root_candidates()[0] in artifacts_path.resolve().parents

    (frontend_root / "index.html").write_text(
        '<script type="module" src="/main.ts"></script>',
        encoding="utf-8",
    )
    (frontend_root / "main.ts").write_text(
        "import { webmcp } from 'stackemic';\nconsole.log(webmcp.toolNames);\n",
        encoding="utf-8",
    )
    config_path = frontend_root / "vite.config.mjs"
    config_path.write_text(
        "import { stackemic } from "
        f"{json.dumps((_TYPESCRIPT_ROOT / 'dist' / 'vite.js').as_uri())};\n"
        "import { webmcp } from "
        f"{json.dumps((_WEBMCP_ROOT / 'dist' / 'index.js').as_uri())};\n"
        "export default {\n"
        f"  root: {json.dumps(str(frontend_root))},\n"
        "  plugins: [stackemic({\n"
        f"    projectKey: {json.dumps(project_key)},\n"
        "    plugins: [webmcp({ surface: 'public' })],\n"
        "  })],\n"
        "  resolve: { alias: {\n"
        "    '@lunisticai/stackemic/browser': "
        f"{json.dumps(str(_TYPESCRIPT_ROOT / 'dist' / 'browser.js'))},\n"
        "    '@lunisticai/stackemic-webmcp': "
        f"{json.dumps(str(_WEBMCP_ROOT / 'dist' / 'index.js'))},\n"
        "  } },\n"
        f"  cacheDir: {json.dumps(str(tmp_path / 'vite-cache'))},\n"
        f"  build: {{ outDir: {json.dumps(str(tmp_path / 'dist'))} }},\n"
        "};\n",
        encoding="utf-8",
    )

    env = os.environ.copy()
    env.pop("STACKEMIC_CACHE_DIR", None)
    try:
        result = subprocess.run(
            ["node", str(_VITE_ENTRY), "build", "--config", str(config_path)],
            cwd=_TYPESCRIPT_ROOT,
            env=env,
            capture_output=True,
            text=True,
            timeout=60,
        )

        assert result.returncode == 0, result.stdout + result.stderr
        bundles = list((tmp_path / "dist" / "assets").glob("*.js"))
        assert bundles
        assert any("CacheParityProbe.probe" in path.read_text(encoding="utf-8") for path in bundles)
    finally:
        shutil.rmtree(artifacts_path.parent, ignore_errors=True)
