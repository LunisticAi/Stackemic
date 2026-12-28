"""A closed application, a home folder of its own, and the coding agent that calls it.

The commands are the real ones, in processes of their own. Codex is the agent: a FastMCP client
connects with exactly the entry that Codex would use.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import tomllib
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from fastmcp import Client
from fastmcp.client.transports import StdioTransport, StreamableHttpTransport
from stackemic.tooling.cli import main

ROOT = Path(__file__).resolve().parents[4]
BIN = "Scripts" if os.name == "nt" else "bin"
EMAIL = "ada@shop.example"

_APP = """from __future__ import annotations

import os

from stackemic import GET, POST, SchemaManagementConfig, Session, Stack, Stackemic
from stackemic.adapters.cli import TyperAdapter
from stackemic.adapters.fastmcp import FastMCPAdapter
from stackemic.adapters.starlette import StarletteAdapter
from stackemic.databases import SQLite
from stackemic.plugins.auth import Auth, AuthConfig, BaseUser
from stackemic.plugins.auth.providers.jwt import JWTConfig


class ShopUser(BaseUser):
    __tablename__ = "shop_users"


class Accounts(Stack(ShopUser)):
    @GET("me")
    def me(self) -> dict[str, str]:
        return {"email": self.current_user.email}

    @GET("region")
    def region(self) -> dict[str, str]:
        return {"region": os.environ.get("SHOP_REGION", "")}

    @POST("password")
    def password(self, new: str) -> dict[str, bool]:
        Session.get(ShopUser, self.current_user.id).set_password(new)
        Session.commit()
        return {"changed": True}


api = Stackemic(
    "shop",
    stacks=[Accounts],
    database=SQLite(DATABASE),
    plugins=[Auth(config=AuthConfig(jwt=JWTConfig(secret_key="shop-test-secret-" * 4),
                                    user_model=ShopUser))],
    adapters=[StarletteAdapter(), FastMCPAdapter(), TyperAdapter()],
    prefix="/api",
    mode="dev",
    schema_management=SchemaManagementConfig(mode="bootstrap"),
)

app = api.app
"""

_SEED = f"""from app import ShopUser, api
from stackemic.core.session import Session
from stackemic.runtime.services.sessions.leases import (
    close_sync_session_lease,
    open_sync_session_lease,
)
from stackemic.tooling.testing.helpers import LifespanTestClient

# The start of the application creates the schema.
with LifespanTestClient(api.app):
    lease = open_sync_session_lease(api.session_factory)
    try:
        with Session.use(lease.db):
            user = ShopUser(email="{EMAIL}", hashed_password="", is_active=True)
            user.set_password("first password")
            lease.db.add(user)
            lease.db.commit()
    finally:
        close_sync_session_lease(lease)
"""


class Shop:
    """One home folder with Codex, and the commands that a user runs in it."""

    def __init__(self, tmp_path: Path) -> None:
        self.root = tmp_path
        self.project = tmp_path / "shop"
        self.home = tmp_path / "home"
        self.bin = tmp_path / "bin"
        self.tools = tmp_path / "tools"
        self.codex = self.home / ".codex" / "config.toml"
        self.credentials = self.home / "data" / "stackemic" / "mcp-credentials"
        self.codex.parent.mkdir(parents=True)
        trusted = self.home / "config" / "stackemic"
        trusted.mkdir(parents=True)
        (trusted / "trusted-workspaces.json").write_text(json.dumps([str(tmp_path.resolve())]))
        uv = shutil.which("uv")
        assert uv is not None
        self.env = {
            **{k: v for k, v in os.environ.items() if not k.startswith("STACKEMIC_")},
            # No coding agent of this machine is on PATH.
            "PATH": os.pathsep.join([str(self.bin), str(Path(uv).parent), "/usr/bin", "/bin"])
            if os.name != "nt"
            else os.environ["PATH"],
            "HOME": str(self.home),
            "XDG_CONFIG_HOME": str(self.home / "config"),
            "XDG_DATA_HOME": str(self.home / "data"),
            "XDG_STATE_HOME": str(self.home / "state"),
            "XDG_CACHE_HOME": str(self.home / "cache"),
            "UV_CACHE_DIR": _uv("cache", "dir"),
            "UV_PYTHON_INSTALL_DIR": _uv("python", "dir"),
            "UV_TOOL_DIR": str(self.tools),
            "UV_TOOL_BIN_DIR": str(self.bin),
            "UV_NO_PROGRESS": "1",
        }
        self.env.pop("VIRTUAL_ENV", None)

    def run(self, *command: str, cwd: Path | None = None) -> subprocess.CompletedProcess[str]:
        result = subprocess.run(
            list(command),
            cwd=cwd or self.project,
            env=self.env,
            capture_output=True,
            text=True,
            timeout=900,
        )
        assert result.returncode == 0, (result.stdout + result.stderr)[-3000:]
        return result

    def stackemic(self, *args: str) -> subprocess.CompletedProcess[str]:
        # The script, as a user runs it: ``python -m`` would import the project's ``mcp.py``.
        return self.run(str(ROOT / ".venv" / BIN / "stackemic"), *args)

    def write_app(self, *, adapters: tuple[str, ...]) -> None:
        args = ["init", str(self.project), "--name", "shop", "--adapter", "starlette"]
        assert main([*args, "--adapters", *adapters, "--no-install", "--yes"]) == 0
        database = json.dumps(str(self.root / "shop.db"))
        (self.project / "app.py").write_text(_APP.replace("DATABASE", database))
        (self.project / "mcp.py").write_text(
            'from app import api\n\nmcp = api.fastmcp.server("support")\n'
        )

    def replace_dependencies(self, lines: list[str]) -> str:
        """The manifest of the project with exactly these dependencies."""
        listed = "".join(f"    {json.dumps(line)},\n" for line in lines)
        return re.sub(
            r"dependencies = \[.*?\n\]",
            lambda _: f"dependencies = [\n{listed}]",
            (self.project / "pyproject.toml").read_text(),
            count=1,
            flags=re.S,
        )

    def add_user(self, *python: str) -> None:
        """Create the schema and the only user, in an environment that has the packages."""
        # A folder without ``mcp.py``, which would hide the package ``mcp``.
        folder = self.root / "seed"
        folder.mkdir()
        shutil.copy(self.project / "app.py", folder)
        (folder / "seed.py").write_text(_SEED)
        self.run(*python, str(folder / "seed.py"))

    def entry(self, name: str) -> dict[str, Any] | None:
        if not self.codex.exists():
            return None
        return tomllib.loads(self.codex.read_text()).get("mcp_servers", {}).get(name)

    async def call(
        self,
        name: str,
        suffix: str,
        arguments: Mapping[str, Any] | None = None,
        *,
        variables: Mapping[str, str] | None = None,
    ) -> Any:
        """Call one tool as Codex does; ``variables`` are in the environment of Codex."""
        found = self.entry(name)
        assert found is not None, f"Codex has no entry {name}."
        env = {**self.env, **(variables or {})}
        transport: StdioTransport | StreamableHttpTransport
        if "url" in found:
            headers = dict(found.get("http_headers", {}))
            for header, variable in found.get("env_http_headers", {}).items():
                if variable in env:
                    headers[header] = env[variable]
            transport = StreamableHttpTransport(found["url"], headers=headers)
        else:
            transport = StdioTransport(
                found["command"], list(found["args"]), env={**env, **found.get("env", {})}
            )
        async with Client(transport) as client:
            (tool,) = [t.name for t in await client.list_tools() if t.name.endswith(suffix)]
            return (await client.call_tool(tool, dict(arguments or {}))).structured_content

    def credential(self) -> Path:
        (found,) = self.credentials.rglob("support.json")
        return found


def _uv(*args: str) -> str:
    result = subprocess.run(["uv", *args], check=True, capture_output=True, text=True)
    return result.stdout.strip()


def _sources() -> dict[str, Path]:
    """Every distribution of this checkout, by name."""
    found = {}
    for manifest in sorted(ROOT.glob("packages/**/pyproject.toml")):
        if "node_modules" not in manifest.parts:
            found[tomllib.loads(manifest.read_text())["project"]["name"]] = manifest.parent
    return found


@contextmanager
def checkout_shop(tmp_path: Path) -> Iterator[Shop]:
    """The application as a source checkout with one user."""
    shop = Shop(tmp_path)
    shop.write_app(adapters=("cli", "fastmcp"))
    sources = _sources()
    named = {"stackemic-core", "stackemic-starlette", "stackemic-cli", "stackemic-fastmcp"}
    wanted = [
        name
        for name in sources
        if name in named
        or name == "stackemic-fastmcp-relay"
        or sources[name].parent.name in {"plugins", "orbits"}
    ]
    # The coding agents are written by the outer CLI, so the project needs no setmyvibe.
    content = shop.replace_dependencies([*wanted, "uvicorn"]).replace(
        "[tool.uv]\n",
        "[tool.uv]\noverride-dependencies = [\"setmyvibe ; sys_platform == 'never'\"]\n",
    )
    content += "\n[tool.uv.sources]\n" + "".join(
        f'{name} = {{ path = "{sources[name].as_posix()}", editable = true }}\n' for name in wanted
    )
    (shop.project / "pyproject.toml").write_text(content)
    shop.run("uv", "sync")
    shop.add_user("uv", "run", "python")
    try:
        yield shop
    finally:
        _stop(shop, "uv", "run", "stackemic")


@contextmanager
def installed_shop(tmp_path: Path, wheels: Path) -> Iterator[Shop]:
    """The application as an installed app with one user."""
    shop = Shop(tmp_path)
    shop.write_app(adapters=("cli", "fastmcp"))
    lines = []
    for wheel in sorted(wheels.glob("*.whl")):
        lines.append(f"{wheel.name.split('-')[0].replace('_', '-')} @ {wheel.as_uri()}")
    content = shop.replace_dependencies(lines)
    content += "\n[tool.hatch.metadata]\nallow-direct-references = true\n"
    (shop.project / "pyproject.toml").write_text(content)
    shop.stackemic("tool", "install", str(shop.project))
    shop.add_user(str(shop.tools / "shop" / BIN / "python"))
    try:
        yield shop
    finally:
        _stop(shop, str(ROOT / ".venv" / BIN / "stackemic"))


def _stop(shop: Shop, *stackemic: str) -> None:
    subprocess.run(
        [*stackemic, "runtime", "stop", "shop"],
        cwd=shop.project,
        env=shop.env,
        capture_output=True,
        timeout=120,
    )
