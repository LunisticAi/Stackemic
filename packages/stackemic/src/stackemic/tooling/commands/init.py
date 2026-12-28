"""Interactive project initialization for the Stackemic CLI."""

from __future__ import annotations

import json
import os
import re
import shlex
import shutil
import subprocess
import sys
from argparse import Namespace
from dataclasses import dataclass, replace
from pathlib import Path

from packaging.specifiers import SpecifierSet
from packaging.version import InvalidVersion, Version

from stackemic.runtime.application_service.file_exports import (
    ADAPTER_APPLICATION_EXPORT_VALUE,
    APPLICATION_EXPORT_VALUE,
    PAYLOAD_DIRECTORY,
    application_payload_key,
)
from stackemic.runtime.services.schema_management.project_files import scaffold_files
from stackemic.tooling.commands.init_wizard import (
    Answers,
    Preset,
    default_packs,
    run_wizard,
    with_primary,
)
from stackemic.tooling.setup.bootstrap import has_rich_ui
from stackemic.tooling.setup.catalog import (
    ADAPTERS,
    INCLUDED_IDS,
    INCLUDED_ORBIT_IDS,
    PACKS,
    PLUGINS,
    extension,
    pack_contents,
    split,
)
from stackemic.tooling.setup.release import (
    ToolInspection,
    ToolStatus,
    dependency_specifier,
    npm_specifier,
    release_line,
)
from stackemic.tooling.terminal import INPUT_ENDED, no_input_message, prompt_blocker

# Adapters that also change the generated application, not only its dependencies.
_GENERATED_ADAPTERS = ("cli", "fastmcp", "swagger")
# The project-local npm package of the TypeScript client. The DevTools and the global
# developer tools (lsp, mcp) come from ``stackemic setup``, not from init.
_TYPESCRIPT_PACKAGE = "@lunisticai/stackemic"
_WORKER_POOLS_URL = (
    "https://github.com/LunisticAi/Stackemic/blob/main/docs/user/06-capabilities/23-worker-pools.md"
)
_AUTH_URL = "https://github.com/LunisticAi/Stackemic/blob/main/docs/user/07-plugins/02-auth.md"


@dataclass(frozen=True)
class InitOptions:
    target: Path
    name: str
    adapter: str
    adapters: tuple[str, ...]
    plugins: tuple[str, ...]
    typescript: bool
    package_manager: str
    install: bool
    dry_run: bool
    layout: str
    upgrade_typescript: bool = False


def normalized_project_name(value: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", value.strip().lower()).strip("-")


def _package_name(name: str) -> str:
    return name.replace("-", "_")


def _prompt_value(label: str, default: str) -> str:
    value = input(f"{label} [{default}]: ").strip()
    return value or default


def _prompt_choice(label: str, choices: tuple[str, ...], default: str) -> str:
    while True:
        value = _prompt_value(f"{label} ({'/'.join(choices)})", default).lower()
        if value in choices:
            return value
        print(f"Choose one of: {', '.join(choices)}")


def _prompt_bool(label: str, *, default: bool) -> bool:
    prompt = "Y/n" if default else "y/N"
    while True:
        value = input(f"{label} [{prompt}]: ").strip().lower()
        if not value:
            return default
        if value in {"y", "yes"}:
            return True
        if value in {"n", "no"}:
            return False
        print("Enter yes or no.")


def _flag_extensions(args: Namespace) -> tuple[tuple[str, ...], tuple[str, ...]] | None:
    """Adapters and plugins from --packs, --adapters, and --plugins, or ``None`` without them."""
    flags = [getattr(args, name, None) for name in ("packs", "adapters", "plugins")]
    if all(value is None for value in flags):
        return None
    packs, adapters, plugins = (value or [] for value in flags)
    from_packs = pack_contents(packs)
    return split([*from_packs[0], *from_packs[1], *adapters, *plugins])


def _prompt_ids(label: str, choices: tuple[str, ...], default: tuple[str, ...]) -> tuple[str, ...]:
    """A comma-separated answer: Enter keeps ``default``, ``-`` selects none."""
    while True:
        raw = input(f"{label} ({', '.join(choices)}), - for none [{','.join(default) or '-'}]: ")
        raw = raw.strip().lower()
        if not raw:
            return default
        if raw == "-":
            return ()
        values = tuple(dict.fromkeys(part.strip() for part in raw.split(",") if part.strip()))
        invalid = [value for value in values if value not in choices]
        if not invalid:
            return values
        print(f"Unknown choice: {', '.join(invalid)}")


def _prompt_extensions(adapter: str) -> tuple[tuple[str, ...], tuple[str, ...]]:
    """The plain packs, adapters, and plugins prompts, for terminals without the styled
    interface. The packs only fill the defaults of the next two prompts."""
    packs = _prompt_ids("Packs", tuple(pack.id for pack in PACKS), default_packs(adapter))
    adapters, plugins = pack_contents(packs)
    extra = tuple(item.id for item in ADAPTERS if item.id != adapter)
    chosen = _prompt_ids("Adapters", extra, tuple(name for name in adapters if name != adapter))
    print(f"Always included plugins: {INCLUDED_IDS}")
    chosen_plugins = _prompt_ids("Plugins", tuple(item.id for item in PLUGINS), plugins)
    return split([*chosen, *chosen_plugins])


class InitCancelled(Exception):
    """The user cancelled the styled wizard, or its input ended."""


def _preset(args: Namespace) -> Preset:
    return Preset(
        name=normalized_project_name(args.name) if args.name else None,
        adapter=args.adapter,
        extensions=_flag_extensions(args),
        typescript=args.typescript,
        package_manager=args.package_manager,
        install=False if args.no_install else None,
    )


def _outdated_typescript(options: InitOptions) -> list[str]:
    """The TypeScript client dependency when it is outside the release line."""
    if not options.typescript:
        return []
    inspection = _inspect_typescript(options.target)
    if inspection.status is ToolStatus.OUTDATED:
        return [f"{_TYPESCRIPT_PACKAGE} ({inspection.detail})"]
    return []


def _wizard_options(
    args: Namespace, target: Path, default_name: str, default_manager: str
) -> InitOptions:
    """The styled wizard. Raises ``InitCancelled`` when the user cancels."""
    from stackemic.tooling.setup.ui_rich import RichUI

    ui = RichUI()
    ui.begin("Stackemic init", str(target))

    def build(answers: Answers) -> InitOptions:
        return InitOptions(
            target=target,
            name=answers.name,
            adapter=answers.adapter,
            adapters=with_primary(answers.adapter, answers.adapters),
            plugins=answers.plugins,
            typescript=answers.typescript,
            package_manager=answers.package_manager,
            install=answers.install,
            dry_run=bool(args.dry_run),
            layout=args.layout,
            upgrade_typescript=bool(args.upgrade_typescript) or answers.upgrade,
        )

    options = run_wizard(
        ui,
        preset=_preset(args),
        default_name=default_name or "my-app",
        default_manager=default_manager,
        build=build,
        plan_lines=_plan_lines,
        outdated=_outdated_typescript,
        dry_run=bool(args.dry_run),
    )
    if options is None:
        raise InitCancelled
    return options


def _resolve_options(args: Namespace) -> InitOptions | None:
    target = Path(args.path).expanduser().resolve()
    default_name = normalized_project_name(target.name)
    default_manager = "uv" if shutil.which("uv") else "pip"

    if not args.yes and has_rich_ui():
        return _wizard_options(args, target, default_name, default_manager)
    if args.yes:
        name = normalized_project_name(args.name or default_name)
        adapter = args.adapter or "starlette"
        adapters, plugins = _flag_extensions(args) or pack_contents(default_packs(adapter))
        typescript = bool(args.typescript)
        package_manager = args.package_manager or default_manager
        install = not args.no_install
        upgrade_typescript = bool(args.upgrade_typescript)
    else:
        print("Stackemic project setup")
        print("=" * 24)
        name = normalized_project_name(_prompt_value("Project name", args.name or default_name))
        adapter = args.adapter or _prompt_choice(
            "Primary adapter", ("starlette", "fastapi"), "starlette"
        )
        adapters, plugins = _flag_extensions(args) or _prompt_extensions(adapter)
        package_manager = args.package_manager or _prompt_choice(
            "Package manager", ("uv", "pip"), default_manager
        )
        install = False if args.no_install else _prompt_bool("Install dependencies", default=True)
        typescript = (
            args.typescript
            if args.typescript is not None
            else _prompt_bool("Add the TypeScript client to this project (npm)", default=False)
        )
        upgrade_typescript = bool(args.upgrade_typescript)

    if not name:
        print("Project name must contain a letter or number.", file=sys.stderr)
        return None

    options = InitOptions(
        target=target,
        name=name,
        adapter=adapter,
        adapters=with_primary(adapter, adapters),
        plugins=plugins,
        typescript=typescript,
        package_manager=package_manager,
        install=install,
        dry_run=bool(args.dry_run),
        layout=args.layout,
        upgrade_typescript=upgrade_typescript,
    )
    _print_plan(options)
    stale = _outdated_typescript(options)
    if stale and not args.yes and not upgrade_typescript and not options.dry_run:
        if not _prompt_bool(f"Update the outdated {', '.join(stale)}", default=False):
            print("Setup cancelled.")
            return None
        options = replace(options, upgrade_typescript=True)
    if not args.yes and not _prompt_bool(
        "Create this project and run the shown installs", default=True
    ):
        print("Setup cancelled.")
        return None
    return options


def _dependencies(options: InitOptions) -> tuple[str, ...]:
    dependencies = [dependency_specifier("stackemic")]
    dependencies.append(dependency_specifier(f"stackemic-{options.adapter}"))
    dependencies.append("uvicorn>=0.54,<1")
    dependencies.extend(
        dependency_specifier(extension(name).distribution)
        for name in (*options.adapters, *options.plugins)
        if name != options.adapter
    )
    return tuple(dependencies)


def _inspect_typescript(target: Path) -> ToolInspection:
    """The state of the project-local TypeScript client package."""
    tool = "typescript"
    if unsafe_path := _unsafe_web_install_path(target):
        return ToolInspection(
            tool,
            ToolStatus.CONFLICTING,
            detail=f"Refusing to use symlinked web install path: {unsafe_path}",
        )
    manifest = target / "package.json"
    if not manifest.exists() or manifest.is_symlink():
        return ToolInspection(tool, ToolStatus.MISSING, detail="project-local npm package")
    try:
        data = json.loads(manifest.read_text(encoding="utf-8"))
        if not isinstance(data, dict):
            raise TypeError
        occurrences: dict[str, list[str]] = {package: [] for package in _WEB_PACKAGES}
        for section in (
            "dependencies",
            "devDependencies",
            "optionalDependencies",
            "peerDependencies",
        ):
            values = data.get(section, {})
            if not isinstance(values, dict):
                raise TypeError
            for package in _WEB_PACKAGES:
                if package in values:
                    occurrences[package].append(str(values[package]))
        specs = [spec for values in occurrences.values() for spec in values]
        if any(not _npm_specifier_valid(spec) for spec in specs):
            return ToolInspection(
                tool, ToolStatus.CONFLICTING, detail="malformed npm dependency spec"
            )
        if any(not values for values in occurrences.values()):
            return ToolInspection(tool, ToolStatus.MISSING, detail="npm package is not configured")
        for values in occurrences.values():
            if len(values) > 1 and any(
                _npm_dependency_compatible(spec) != _npm_dependency_compatible(values[0])
                for spec in values[1:]
            ):
                return ToolInspection(
                    tool,
                    ToolStatus.CONFLICTING,
                    detail="contradictory dependency specs",
                )
        if not all(_npm_dependency_compatible(spec) for spec in specs):
            return ToolInspection(
                tool,
                ToolStatus.OUTDATED,
                detail="npm package is outside release line",
            )
        installed = []
        for package in _WEB_PACKAGES:
            installed_manifest = target / "node_modules" / package / "package.json"
            if not installed_manifest.exists():
                return ToolInspection(tool, ToolStatus.MISSING, detail="npm packages not installed")
            installed_data = json.loads(installed_manifest.read_text(encoding="utf-8"))
            installed.append(Version(str(installed_data["version"])))
    except (OSError, UnicodeError, KeyError, TypeError, json.JSONDecodeError):
        return ToolInspection(tool, ToolStatus.CONFLICTING, detail="malformed package manifest")
    except InvalidVersion:
        return ToolInspection(tool, ToolStatus.CONFLICTING, detail="malformed npm package version")
    lower, upper = release_line()
    if not all(lower <= version < upper for version in installed):
        return ToolInspection(
            tool, ToolStatus.OUTDATED, detail="installed npm package is outside release line"
        )
    return ToolInspection(tool, ToolStatus.COMPATIBLE, detail="project-local npm package")


_WEB_PACKAGES = (_TYPESCRIPT_PACKAGE,)


def _unsafe_web_install_path(target: Path) -> Path | None:
    node_modules = target / "node_modules"
    candidates = [node_modules, node_modules / _TYPESCRIPT_PACKAGE.split("/")[0]]
    for package in _WEB_PACKAGES:
        package_path = node_modules / package
        candidates.extend((package_path, package_path / "package.json"))
    return next((path for path in candidates if path.is_symlink()), None)


def _web_package_data(
    path: Path, project_name: str | None = None, *, replace_outdated: bool = False
) -> dict[str, object]:
    if path.is_symlink():
        raise ValueError(f"Refusing to modify symlink: {path}")
    if path.exists():
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, UnicodeError, json.JSONDecodeError) as exc:
            raise ValueError(f"Malformed package manifest: {path}") from exc
        if not isinstance(data, dict):
            raise ValueError(f"Malformed package manifest: {path}")
    else:
        data = {}
        if project_name:
            data["name"] = project_name
        data["private"] = True
    dev_dependencies = data.setdefault("devDependencies", {})
    if not isinstance(dev_dependencies, dict):
        raise ValueError(f"Malformed package manifest: {path}")
    sections = ("dependencies", "devDependencies", "optionalDependencies", "peerDependencies")
    for section in sections:
        if section in data and not isinstance(data[section], dict):
            raise ValueError(f"Malformed package manifest: {path}")
    desired = npm_specifier()
    for package in _WEB_PACKAGES:
        configured = False
        for section in sections:
            existing = data.get(section, {})
            if isinstance(existing, dict) and package in existing:
                configured = True
                specifier = str(existing[package])
                if not _npm_specifier_valid(specifier):
                    raise ValueError(f"Conflicting dependency: {package} ({specifier})")
                if not _npm_dependency_compatible(specifier) and not replace_outdated:
                    raise ValueError(f"Outdated dependency: {package} ({specifier})")
                if replace_outdated and not _npm_dependency_compatible(specifier):
                    existing[package] = desired
        if not configured:
            dev_dependencies[package] = desired
    return data


def _merge_web_package_json(path: Path) -> bool:
    data = _web_package_data(path)
    rendered = json.dumps(data, indent=2, ensure_ascii=False) + "\n"
    if path.exists() and path.read_text(encoding="utf-8") == rendered:
        return False
    path.write_text(rendered, encoding="utf-8")
    return True


def _render_web_package_json(
    path: Path, project_name: str | None = None, *, replace_outdated: bool = False
) -> str:
    return (
        json.dumps(
            _web_package_data(path, project_name, replace_outdated=replace_outdated),
            indent=2,
            ensure_ascii=False,
        )
        + "\n"
    )


def _npm_dependency_compatible(specifier: str) -> bool:
    current, upper = release_line()
    if re.fullmatch(r"\d+(?:\.\d+){2}", specifier):
        return bool(current <= Version(specifier) < upper)
    if specifier.startswith("^"):
        try:
            value = Version(specifier[1:])
        except InvalidVersion:
            return False
        return bool(
            current.major == 0 and value.major == current.major and value.minor == current.minor
        )
    if specifier.startswith("~"):
        try:
            value = Version(specifier[1:])
        except InvalidVersion:
            return False
        return bool(value.major == current.major and value.minor == current.minor)
    npm_range = re.fullmatch(r">=(\d+(?:\.\d+){2})\s+<(\d+(?:\.\d+){2})", specifier)
    if npm_range:
        lower_bound = Version(npm_range.group(1))
        upper_bound = Version(npm_range.group(2))
        return bool(lower_bound <= current < upper_bound and upper_bound == upper)
    try:
        return current in SpecifierSet(specifier)
    except Exception:
        return False


def _npm_specifier_valid(specifier: str) -> bool:
    if re.fullmatch(r"\d+(?:\.\d+){2}", specifier):
        try:
            Version(specifier)
        except InvalidVersion:
            return False
        return True
    if specifier.startswith(("^", "~")):
        try:
            Version(specifier[1:])
        except InvalidVersion:
            return False
        return True
    if re.fullmatch(r">=\d+(?:\.\d+){2}\s+<\d+(?:\.\d+){2}", specifier):
        return True
    try:
        SpecifierSet(specifier)
    except Exception:
        return False
    return True


def _render_pyproject(options: InitOptions) -> str:
    dependencies = "\n".join(f'    "{dependency}",' for dependency in _dependencies(options))
    scripts: list[str] = [f'"{options.name}-serve" = "stackemic.adapters.asgi.launcher:main"']
    adapter_applications: list[str] = []
    adapter_owner = f"{len(options.name)}-{options.name}"
    package = _package_name(options.name) if options.layout == "src" else None

    def export_value(interface: str, attribute: str) -> str:
        # The src layout names its module; the flat layout names the file loader.
        if package is not None:
            return f"{package}.{interface}:{attribute}"
        return ADAPTER_APPLICATION_EXPORT_VALUE

    if "cli" in options.adapters:
        scripts.append(f'"{options.name}" = "stackemic.adapters.cli.launcher:main"')
        adapter_applications.append(f'"{adapter_owner}.cli" = "{export_value("cli", "cli")}"')
    if "fastmcp" in options.adapters:
        scripts.append(f'"{options.name}-mcp" = "stackemic.adapters.fastmcp.launcher:main"')
        adapter_applications.append(f'"{adapter_owner}.mcp" = "{export_value("mcp", "mcp")}"')
    scripts_section = "\n[project.scripts]\n" + "\n".join(scripts) + "\n" if scripts else ""
    adapter_section = (
        '\n[project.entry-points."stackemic.adapter-applications"]\n'
        + "\n".join(adapter_applications)
        + "\n"
        if adapter_applications
        else ""
    )
    payload_key = application_payload_key(options.name, options.name)
    payload_directory = f"{PAYLOAD_DIRECTORY}/{payload_key}"
    if package is not None:
        application_value = f"{package}.app:api"
        wheel_section = f'[tool.hatch.build.targets.wheel]\npackages = ["src/{package}"]\n'
    else:
        application_value = APPLICATION_EXPORT_VALUE
        wheel_section = (
            "[tool.hatch.build.targets.wheel]\n"
            'include = ["/*.py"]\n'
            f'dev-mode-dirs = ["{PAYLOAD_DIRECTORY}"]\n\n'
            "[tool.hatch.build.targets.wheel.sources]\n"
            f'"" = "{payload_directory}"\n'
        )
    return f'''[build-system]
requires = ["hatchling"]
build-backend = "hatchling.build"

[project]
name = "{options.name}"
version = "0.1.0"
requires-python = ">=3.11"
dependencies = [
{dependencies}
]
{scripts_section}
[project.entry-points."stackemic.apps"]
"{options.name}" = "{application_value}"
{adapter_section}
{wheel_section}
[tool.uv]
package = true
'''


def _render_access(options: InitOptions) -> str:
    return '''"""The permissions and roles of this application.

A route names the permissions that it needs with permissions=[...]. A role is a named set
of permissions that an admin gives to a user or to a node.
"""

from stackemic.access import Access

access = Access(
    permissions=("items.read", "items.write"),
    roles={
        "reader": ("items.read",),
        "editor": ("items.read", "items.write"),
    },
)
'''


_MCP_EXPORT = """# Each tool keeps the access rule of its route, so an anonymous call is refused. A coding agent
# gets a credential with `stackemic mcp setup`. To open the selected
# endpoints to every caller, use api.fastmcp.server(access="public").
mcp = api.fastmcp.server()
"""


_ITEM_STACK = """# A route refuses anonymous callers. Add the Auth plugin, or open one route with @GET(auth=False).
class Item(Stack(BaseModel)):
    __tablename__ = "items"

    title: Mapped[str] = mapped_column(String(160), nullable=False)

    @POST
    def create(self, title):
        row = Item(title=title)
        Session.add(row)
        Session.commit()
        return row

    @GET
    def list(self):
        return Session.query(Item).order_by(Item.created_at.desc()).all()


"""


def _render_item_stack() -> str:
    return (
        "from __future__ import annotations\n\n"
        "from stackemic import GET, POST, BaseModel, Session, Stack\n"
        "from stackemic.schema import Mapped, String, mapped_column\n\n\n"
        + _ITEM_STACK.rstrip()
        + "\n"
    )


def _render_app(options: InitOptions) -> str:
    primary_adapter_class = {
        "starlette": "StarletteAdapter",
        "fastapi": "FastAPIAdapter",
    }[options.adapter]
    src = options.layout == "src"
    imports = [
        "from stackemic import Stackemic"
        if src
        else "from stackemic import GET, POST, BaseModel, Session, Stack, Stackemic"
    ]
    adapter_imports = [f"from stackemic.adapters.{options.adapter} import {primary_adapter_class}"]
    adapters = [f"{primary_adapter_class}()"]
    if "cli" in options.adapters:
        adapter_imports.append("from stackemic.adapters.cli import TyperAdapter")
        adapters.append("TyperAdapter()")
    if "fastmcp" in options.adapters:
        adapter_imports.append("from stackemic.adapters.fastmcp import FastMCPAdapter")
        adapters.append("FastMCPAdapter()")
    if "swagger" in options.adapters:
        adapter_imports.append("from stackemic.adapters.swagger import SwaggerAdapter")
        adapters.append("SwaggerAdapter()")

    imports.extend(sorted(adapter_imports))
    imports.append("from stackemic.databases import SQLite")
    if src:
        imports.append(f"from {_package_name(options.name)}.domains.items.stack import Item")
    else:
        imports.append("from stackemic.schema import Mapped, String, mapped_column")
    item_stack = "" if src else _ITEM_STACK
    access_import = (
        f"from {_package_name(options.name)}.access import access"
        if src
        else "from access import access"
    )

    adapter_lines = "\n".join(f"        {adapter}," for adapter in adapters)
    return f'''from __future__ import annotations

{chr(10).join(imports)}

{access_import}


{item_stack}api = Stackemic(
    "{options.name}",
    stacks=[Item],
    database=SQLite("app.db"),
    access=access,
    adapters=[
{adapter_lines}
    ],
    prefix="/api",
    mode="dev",
)

app = api.app
'''


REVISION_COMMAND = 'alembic revision --autogenerate -m "initial schema"'


def _project_command(options: InitOptions, program: str) -> str:
    """The command that runs ``program`` of the project's own environment, from its folder."""

    if options.package_manager == "uv":
        return f"uv run {program}"
    folder = _environment_python(options.target).parent.relative_to(options.target)
    return str(folder / program)


def _render_readme(options: InitOptions) -> str:
    application_root = f"src/{_package_name(options.name)}/" if options.layout == "src" else ""
    application_module = f"{_package_name(options.name)}.app" if application_root else "app"
    if options.package_manager == "uv":
        install_commands = "uv sync"
    else:
        install_commands = (
            f"{Path(sys.executable).name} -m venv .venv\n{_project_command(options, 'python')} "
            "-m pip install -e ."
        )
    run_command = _project_command(options, f"{options.name}-serve")
    alembic = _project_command(options, "alembic")
    adapters = ", ".join(options.adapters) or "none"
    plugins = ", ".join(options.plugins) or "none"
    typescript = "yes" if options.typescript else "no"
    guidance: list[str] = []
    external_commands: list[str] = []
    export_modules: list[str] = []
    if "cli" in options.adapters:
        external_commands.append(f"- CLI: `{_project_command(options, options.name)} --help`")
        export_modules.append("`cli.py`")
    if "fastmcp" in options.adapters:
        external_commands.append(
            f"- MCP stdio: `{_project_command(options, f'{options.name}-mcp')}`. "
            "`stackemic mcp setup` registers it in your coding agents. It creates "
            "the credential that a closed route needs: add an authentication plugin and one user "
            'first. To open the endpoints instead, write `api.fastmcp.server(access="public")` in '
            "`mcp.py`."
        )
        export_modules.append("`mcp.py`")
    if external_commands:
        module_names = " and ".join(export_modules)
        section = [
            "## External applications\n\n",
            f"{module_names} only export native applications. Package scripts "
            "load those declared exports through the installed Stackemic runtime.\n\n",
            "\n".join(external_commands),
            "\n\n",
        ]
        if "fastmcp" in options.adapters:
            section.append(
                "From a source checkout, the same module loads directly with native tools, "
                f"for example `fastmcp run {application_root}mcp.py:mcp --skip-env`. "
                "Native FastMCP owns that "
                "process; it does not share state with the installed persistent runtime.\n"
            )
        section.append(
            "After installing project dependencies, choose one of these alternatives "
            "from the project root (do not run both install commands):\n\n"
        )
        if "cli" in options.adapters:
            section.append(f"```bash\nstackemic tool cli install .\n{options.name} --help\n```\n\n")
        if "fastmcp" in options.adapters:
            section.append(
                f"```bash\nstackemic tool mcp install .\n{options.name}-mcp\n```\n\n"
                "For multiple declared MCP exports, select a registered public server "
                "with `--server NAME`. An entry-point attribute such as `mcp` is not "
                "necessarily the public server name; the installed probe confirms it.\n\n"
            )
        section.append(
            "Either adapter installation installs one distribution with all its "
            "declared scripts. An existing uv tool or executable is not replaced. "
            "Register the MCP servers in your coding agents with `stackemic mcp setup`.\n"
        )
        guidance.append("".join(section))
    if options.typescript:
        guidance.append(
            "## TypeScript client\n\n`@lunisticai/stackemic` is a local npm development "
            "dependency. Node 24.18.x and npm 11.5.x are required.\n\n"
            "Install it with:\n\n```bash\nnpm install\n```\n\n"
            "The DevTools (`stackemic-devtools`), the language server, and the developer MCP "
            "server are global tools: install them with `stackemic setup`.\n"
        )
    tool_guidance = ""
    if guidance:
        tool_guidance = "\n" + "\n".join(guidance)
    return f"""# {options.name}

Stackemic project generated by `stackemic init`.

- Primary adapter: `{options.adapter}`
- Adapters: {adapters}
- Plugins: {plugins} (always included: {INCLUDED_IDS})
- Orbits: {INCLUDED_ORBIT_IDS} are installed; pass the ones you use in `orbits=[...]`
- TypeScript client: {typescript}

`{application_root}access.py` declares the permissions and roles of the application.

## Install

```bash
{install_commands}
```

## Run

```bash
{run_command}
```

The server listens on http://127.0.0.1:8000. To use another port, run `{run_command} --port 8001`.
After a source change, the next command starts a new runtime, and this server ends: start it again.
The application keeps running in the background after you stop this command. Stop it with
`{_project_command(options, "stackemic")} runtime stop {options.name}`.

## Open a route

Each route refuses anonymous callers with status 403. To open one route, add `auth=False` to it:

```python
@GET(auth=False)
def list(self):
    return Session.query(Item).order_by(Item.created_at.desc()).all()
```

To know your callers, add the `Auth` plugin. See [Authentication]({_AUTH_URL}).

## Create the first revision

The first development start builds the tables from the models. After it, and before the first
deployment, write the schema as a revision, read it, and commit it:

```bash
{_project_command(options, REVISION_COMMAND)}
{alembic} stamp heads   # once, on the development database that the start built
```

After each model change, run: `{alembic} revision --autogenerate -m "<change>"`.
In CI, run `{alembic} upgrade heads && {alembic} check` on a new database.

## Run heavy endpoints in worker processes

Python runs one thread at a time, so heavy Python work in one endpoint slows down all the
others. To run such an endpoint in its own processes, create `{application_root}workers.py`:

```python
from {application_module} import api

api.workers.pool("heavy", endpoints=["Item.list"], processes=4)
```

The endpoint and its callers do not change. Each process loads the whole application, so it
needs its own memory. See [Run endpoints in worker processes]({_WORKER_POOLS_URL}).
{tool_guidance}
"""


def _render_files(options: InitOptions) -> dict[str, str]:
    # The application root holds app.py, cli.py, mcp.py and access.py: the project
    # root (flat layout) or the package src/<package>/ (src layout).
    package = _package_name(options.name) if options.layout == "src" else None
    root = f"src/{package}/" if package is not None else ""
    app_module = f"{package}.app" if package is not None else "app"
    files = {
        ".gitignore": ".venv/\n__pycache__/\n*.db\n.stackemic-cache/\n",
        "README.md": _render_readme(options),
        f"{root}access.py": _render_access(options),
        f"{root}app.py": _render_app(options),
        "pyproject.toml": _render_pyproject(options),
        **scaffold_files(f"{app_module}:api"),
    }
    if "cli" in options.adapters:
        files[f"{root}cli.py"] = f"from {app_module} import api\n\ncli = api.typer.application()\n"
    if "fastmcp" in options.adapters:
        files[f"{root}mcp.py"] = f"from {app_module} import api\n\n{_MCP_EXPORT}"
    if package is not None:
        for folder in ("", "domains/", "domains/items/"):
            files[f"{root}{folder}__init__.py"] = ""
        files[f"{root}domains/items/stack.py"] = _render_item_stack()
    return files


def _check_node_npm() -> str | None:
    requirements = (("node", "24.18", "25"), ("npm", "11.5.1", "12"))
    for command, minimum, maximum in requirements:
        executable = shutil.which(command)
        if not executable:
            return f"{command} is required for web tools. Install {command} {minimum} or newer."
        try:
            result = subprocess.run(
                [executable, "--version"], capture_output=True, text=True, check=False
            )
            if result.returncode:
                raise InvalidVersion("command failed")
            version = Version((result.stdout or result.stderr).strip().lstrip("v"))
        except (OSError, InvalidVersion, TypeError):
            return f"Could not read {command} version. Require {minimum} <= {command} < {maximum}."
        if not (Version(minimum) <= version < Version(maximum)):
            return f"Unsupported {command} {version}. Require {minimum} <= {command} < {maximum}."
    return None


def _project_inventory(target: Path) -> tuple[str, ...]:
    names = (
        "pyproject.toml",
        "setup.py",
        "setup.cfg",
        ".venv",
        "uv.lock",
        "poetry.lock",
        "requirements.txt",
        "package.json",
        "package-lock.json",
        "yarn.lock",
        "pnpm-lock.yaml",
        "node_modules",
    )
    return tuple(name for name in names if (target / name).exists())


def _environment_python(target: Path) -> Path:
    relative = Path("Scripts/python.exe") if os.name == "nt" else Path("bin/python")
    return target / ".venv" / relative


def _install_commands(options: InitOptions) -> tuple[list[str], ...]:
    if options.package_manager == "uv":
        return ["uv", "sync"], ["uv", "run", "stackemic", "doctor"]
    environment_python = _environment_python(options.target)
    return (
        [sys.executable, "-m", "venv", str(options.target / ".venv")],
        [str(environment_python), "-m", "pip", "install", "-e", str(options.target)],
        [str(environment_python), "-m", "stackemic.tooling.cli", "doctor"],
    )


def _plan_lines(options: InitOptions) -> list[str]:
    """The project, its choices, the files to create, and the commands to run."""
    lines: list[str] = []
    lines.append(f"Project: {options.name}")
    lines.append(f"Directory: {options.target}")
    lines.append(f"Adapter: {options.adapter}")
    lines.append(f"Layout: {options.layout}")
    lines.append(f"Adapters: {', '.join(options.adapters) or 'none'}")
    lines.append(
        f"Plugins: {', '.join(options.plugins) or 'none'} (always included: {INCLUDED_IDS})"
    )
    lines.append(f"Orbits: installed, not active: {INCLUDED_ORBIT_IDS}")
    lines.append(f"TypeScript client: {'yes' if options.typescript else 'no'}")
    existing = _project_inventory(options.target)
    lines.append(f"Existing project files: {', '.join(existing) or 'none'}")
    for filename in _render_files(options):
        lines.append(f"Create: {options.target / filename}")
    if options.typescript:
        lines.append(f"Merge: {options.target / 'package.json'}")
    if options.install:
        commands = _install_commands(options)
        for command in commands[:-1]:
            lines.append(f"Install: {shlex.join(command)}")
        lines.append(f"Verify: {shlex.join(commands[-1])}")
    else:
        lines.append("Install: skipped")
    if options.dry_run:
        lines.append("Mode: dry run")
    return lines


def _print_plan(options: InitOptions) -> None:
    print("")
    for line in _plan_lines(options):
        print(line)
    print("")


def handle_init(args: Namespace) -> int:
    """Create a safe, reproducible Stackemic starter project."""
    if not args.yes and (blocker := prompt_blocker()) is not None:
        print(no_input_message(blocker), file=sys.stderr)
        return 2
    try:
        options = _resolve_options(args)
    except InitCancelled:
        print("Setup cancelled. Nothing was created.", file=sys.stderr)
        return 2
    except EOFError:
        print(f"\n{INPUT_ENDED} Setup cancelled.", file=sys.stderr)
        return 2
    if options is None:
        return 1
    if options.layout == "src" and not _package_name(options.name).isidentifier():
        print(
            "The project name must start with a letter for --layout src: "
            "it names the package src/<name>.",
            file=sys.stderr,
        )
        return 1

    created = not options.target.exists()
    files = _render_files(options)
    if options.target.exists() and not options.target.is_dir():
        print(f"Project path is not a directory: {options.target}", file=sys.stderr)
        return 1

    web_manifest = options.target / "package.json"
    web_inspection = _inspect_typescript(options.target) if options.typescript else None
    if web_inspection and web_inspection.status is ToolStatus.CONFLICTING:
        print(
            f"Conflicting TypeScript client configuration: {web_inspection.detail}", file=sys.stderr
        )
        return 1
    configuration_outdated = bool(
        web_inspection and web_inspection.detail == "npm package is outside release line"
    )
    web_content: str | None = None
    if options.typescript:
        if configuration_outdated and not options.dry_run and not options.upgrade_typescript:
            print(
                "An outdated TypeScript client dependency requires --upgrade-typescript.",
                file=sys.stderr,
            )
            return 1
        try:
            web_content = _render_web_package_json(
                web_manifest,
                options.name,
                replace_outdated=options.upgrade_typescript,
            )
        except ValueError as exc:
            print(str(exc), file=sys.stderr)
            return 1
    web_needs_install = web_inspection is not None and web_inspection.status in {
        ToolStatus.MISSING,
        ToolStatus.OUTDATED,
    }
    conflicts: list[Path] = []
    for filename, content in files.items():
        destination = options.target / filename
        if destination.is_symlink():
            conflicts.append(destination)
            continue
        if not destination.exists():
            continue
        if not destination.is_file():
            conflicts.append(destination)
            continue
        try:
            existing_content = destination.read_text(encoding="utf-8")
        except (OSError, UnicodeError):
            conflicts.append(destination)
            continue
        if existing_content != content:
            conflicts.append(destination)
    if conflicts:
        print("Refusing to overwrite changed project files:", file=sys.stderr)
        for conflict in conflicts:
            print(f"  {conflict}", file=sys.stderr)
        return 1

    if options.dry_run:
        return 0

    installs = options.install and created
    if options.install and not created:
        print("Skipped installs: the target directory existed before init.")

    if installs and options.typescript and (error := _check_node_npm()):
        print(error, file=sys.stderr)
        return 1

    if installs and options.package_manager == "uv" and not shutil.which("uv"):
        print(
            "uv is required for selected installation. Install uv or use --no-install.",
            file=sys.stderr,
        )
        return 1

    options.target.mkdir(parents=True, exist_ok=True)
    for filename, content in files.items():
        destination = options.target / filename
        destination.parent.mkdir(parents=True, exist_ok=True)
        if not destination.exists():
            try:
                with destination.open("x", encoding="utf-8") as generated_file:
                    generated_file.write(content)
            except FileExistsError:
                print(f"Refusing to overwrite project file: {destination}", file=sys.stderr)
                return 1

    web_changed = False
    if web_content is not None:
        web_changed = (
            not web_manifest.exists() or web_manifest.read_text(encoding="utf-8") != web_content
        )
        if web_changed:
            web_manifest.write_text(web_content, encoding="utf-8")

    if installs:
        commands: list[list[str]] = []
        if options.package_manager == "uv":
            commands.append(["uv", "sync"])
            commands.append(["uv", "run", "stackemic", "doctor"])
        else:
            commands.extend(_install_commands(options))
        if options.typescript and (web_changed or web_needs_install):
            commands.append(["npm", "install"])
        for command in commands:
            result = subprocess.run(command, cwd=options.target, check=False)
            if result.returncode:
                print(
                    f"Command failed ({result.returncode}): {shlex.join(command)}", file=sys.stderr
                )
                return result.returncode

    print(f"Stackemic project ready: {options.target}")
    if not installs:
        for command in _install_commands(options)[:-1]:
            print(f"Install dependencies with: {shlex.join(command)}")
    print(f"Run with: {_project_command(options, f'{options.name}-serve')}")
    revision = _project_command(options, REVISION_COMMAND)
    print(f"After the first start, create the first revision with: {revision}")
    return 0


__all__ = ["handle_init"]
