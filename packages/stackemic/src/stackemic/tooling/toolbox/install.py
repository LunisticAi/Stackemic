"""Inspect and install one declared application wheel as one uv tool."""

from __future__ import annotations

import configparser
import hashlib
import json
import os
import re
import shutil
import subprocess
import tempfile
from dataclasses import dataclass, replace
from email.parser import Parser
from pathlib import Path
from typing import Any, Callable
from zipfile import BadZipFile, ZipFile

from packaging.requirements import Requirement
from packaging.utils import canonicalize_name, parse_wheel_filename
from packaging.version import Version

from stackemic.runtime.application_service.file_exports import (
    ADAPTER_APPLICATION_EXPORT_VALUE,
    APPLICATION_EXPORT_VALUE,
    PAYLOAD_DIRECTORY,
    application_package,
    application_payload_key,
    is_application_export_value,
    parse_adapter_export_name,
)
from stackemic.runtime.application_service.layout import require_application_layout

from .bootstrap import TOOL_EXTRAS_ENVIRONMENT_KEY
from .local_sources import build_clean_wheel, prepare_install_sources
from .probe_protocol import (
    PROBE_ERROR_PREFIX,
    PROBE_PROTOCOL,
    PROBE_PROTOCOL_DIFFERS,
    PROBE_PROTOCOL_EXIT,
)


class _WheelEntryPoints(configparser.ConfigParser):
    def optionxform(self, optionstr: str) -> str:
        return optionstr


@dataclass(frozen=True)
class InstallPlan:
    wheel: Path
    distribution: str
    version: str
    application: str
    interface: str
    surface: str | None  # Requested public name, not an entry-point attribute.
    export_names: tuple[str, ...]  # Attribute names; probe resolves registered surfaces.
    executable: str
    script_target: str
    scripts: tuple[str, ...]
    payload_hashes: tuple[tuple[str, str], ...]
    script_entries: tuple[tuple[str, str], ...] = ()
    requirements: tuple[str, ...] = ()
    extras: tuple[str, ...] = ()


def selected_extras() -> tuple[str, ...]:
    """The project extras that the outer `stackemic tool` command selected."""

    value = os.environ.get(TOOL_EXTRAS_ENVIRONMENT_KEY, "")
    return tuple(item for item in value.split(",") if item)


def wheel_requirement(wheel: Path, extras: tuple[str, ...]) -> str:
    """The uv requirement for ``wheel`` with its selected ``extras``."""

    return f"{wheel}[{','.join(extras)}]" if extras else str(wheel)


def plan_install(
    wheel: Path,
    interface: str,
    surface: str | None = None,
    *,
    script_target: str | None = None,
    extras: tuple[str, ...] = (),
) -> InstallPlan:
    """Require a single canonical app and complete scripts/payload before uv mutation."""
    targets = {
        "cli": "stackemic.adapters.cli.launcher:main",
        "mcp": "stackemic.adapters.fastmcp.launcher:main",
    }
    target = script_target or targets.get(interface)
    if not target and interface != "app":
        raise ValueError(f"No executable target declared for interface '{interface}'.")
    if surface is not None and not surface.strip():
        raise ValueError("Requested surface must not be empty.")
    try:
        with ZipFile(wheel) as archive:
            names = archive.namelist()
            metadata_files = [
                name
                for name in names
                if name.count("/") == 1 and name.endswith(".dist-info/METADATA")
            ]
            if len(metadata_files) != 1 or len(names) != len(set(names)):
                raise ValueError("Wheel requires one METADATA record and unique files.")
            info = metadata_files[0].removesuffix("METADATA")
            if info + "WHEEL" not in names:
                raise ValueError("Wheel is missing WHEEL metadata.")
            metadata = Parser().parsestr(archive.read(metadata_files[0]).decode("utf-8"))
            distribution = canonicalize_name(metadata.get("Name", ""))
            provided = {
                canonicalize_name(item) for item in metadata.get_all("Provides-Extra") or ()
            }
            extras = tuple(dict.fromkeys(canonicalize_name(item) for item in extras))
            unknown = sorted(set(extras) - provided)
            if unknown:
                raise ValueError(
                    f"Project declares no extra {', '.join(unknown)}; "
                    f"it declares: {', '.join(sorted(provided)) or '<none>'}."
                )
            version = metadata.get("Version", "")
            wheel_name, wheel_version, _, _ = parse_wheel_filename(Path(wheel).name)
            if (
                not distribution
                or not version
                or wheel_name != distribution
                or wheel_version != Version(version)
            ):
                raise ValueError("Wheel distribution identity is malformed.")
            expected_info = {
                f"{distribution.replace('-', '_')}-{version}.dist-info/",
                f"{distribution}-{version}.dist-info/",
            }
            if info not in expected_info:
                raise ValueError("Wheel dist-info identity is malformed.")
            config = _WheelEntryPoints(interpolation=None, strict=True)
            config.read_string(archive.read(info + "entry_points.txt").decode("utf-8"))
            apps = dict(config.items("stackemic.apps"))
            if len(apps) != 1 or not is_application_export_value(next(iter(apps.values()))):
                raise ValueError(
                    "Wheel requires one stackemic.apps export: "
                    f"'{APPLICATION_EXPORT_VALUE}' (flat layout) or '<package>.app:api' "
                    "(src layout)."
                )
            application = next(iter(apps))
            if not application.strip() or application != application.strip():
                raise ValueError("Invalid application export name.")
            # The src layout ships its application root as the package <package>/;
            # the flat layout ships its root modules in the private payload.
            package = application_package(next(iter(apps.values())))
            prefix = (
                f"{package}/"
                if package is not None
                else f"{PAYLOAD_DIRECTORY}/{application_payload_key(distribution, application)}/"
            )
            payload_files = sorted(
                name for name in names if name.startswith(prefix) and not name.endswith("/")
            )
            if prefix + "app.py" not in payload_files:
                raise ValueError(
                    f"Missing application module: {prefix}app.py."
                    if package is not None
                    else f"Missing private application payload: {prefix}app.py."
                )
            if any(part in ("", ".", "..") for name in payload_files for part in name.split("/")):
                raise ValueError("Wheel has an invalid private application payload path.")
            exports = (
                dict(config.items("stackemic.adapter-applications"))
                if config.has_section("stackemic.adapter-applications")
                else {}
            )
            if not exports and interface != "app":
                raise ValueError(f"No '{interface}' adapter export declared.")
            available: list[str] = []
            for name, value in exports.items():
                owner, declared_interface, export = parse_adapter_export_name(name)
                expected_value = (
                    f"{package}.{declared_interface}:{export or declared_interface}"
                    if package is not None
                    else ADAPTER_APPLICATION_EXPORT_VALUE
                )
                if owner != application or value.strip() != expected_value:
                    raise ValueError(
                        f"Unowned or noncanonical adapter export: {name}; "
                        f"it must declare '{expected_value}'."
                    )
                if prefix + declared_interface + ".py" not in payload_files:
                    raise ValueError(
                        f"Missing adapter module: {prefix}{declared_interface}.py."
                        if package is not None
                        else f"Missing private adapter payload: {prefix}{declared_interface}.py."
                    )
                if interface == "app":
                    available.append(f"{declared_interface}.{export or declared_interface}")
                elif declared_interface == interface:
                    available.append(export or declared_interface)
            if not available and interface != "app":
                raise ValueError(f"No '{interface}' adapter export declared.")
            if interface != "app" and surface is None and len(available) != 1:
                raise ValueError(
                    f"Ambiguous {interface} export; select a public surface; export attributes: {', '.join(available)}"
                )
            # A suffix selects a Python attribute, not its registered surface name.
            # Named requests must be checked against the installed native objects.
            # Compile shipped Python before mutating an isolated tool environment.
            for name in payload_files:
                if name.endswith(".py"):
                    try:
                        compile(archive.read(name), name, "exec")
                    except SyntaxError as exc:
                        raise ValueError(
                            f"Invalid application payload Python syntax in {name}:{exc.lineno}: {exc.msg}."
                        ) from None
            scripts = dict(config.items("console_scripts"))
            if not scripts or any(
                not re.fullmatch(r"[A-Za-z0-9](?:[A-Za-z0-9._-]*[A-Za-z0-9])?", name)
                or not value.strip()
                for name, value in scripts.items()
            ):
                raise ValueError("Wheel has invalid console scripts.")
            if os.name == "nt" and len({name.casefold() for name in scripts}) != len(scripts):
                raise ValueError("Wheel has colliding console scripts.")
            matches = (
                sorted(name for name, value in scripts.items() if value == target)
                if target
                else sorted(scripts)
            )
            if not matches or (target and len(matches) != 1):
                raise ValueError(f"Expected one {interface} executable script for {target}.")
            selected = matches[0]
            return InstallPlan(
                Path(wheel),
                distribution,
                version,
                application,
                interface,
                surface,
                tuple(sorted(available)),
                selected,
                scripts[selected],
                tuple(sorted(scripts)),
                tuple(
                    (name, hashlib.sha256(archive.read(name)).hexdigest()) for name in payload_files
                ),
                tuple(sorted(scripts.items())),
                tuple(metadata.get_all("Requires-Dist", []) or ()),
                extras,
            )
    except (BadZipFile, OSError, KeyError, configparser.Error, UnicodeError) as exc:
        raise ValueError(f"Malformed wheel '{wheel}': {type(exc).__name__}.") from exc
    except (ValueError, TypeError) as exc:
        if str(exc).startswith("Invalid wheel filename") or str(exc).startswith("Invalid version"):
            raise ValueError(f"Malformed wheel '{wheel}': invalid distribution identity.") from exc
        raise


def _uv_output(args: list[str]) -> str:
    result = subprocess.run(args, capture_output=True, text=True, check=False)
    if result.returncode:
        raise RuntimeError(f"uv command failed ({result.returncode}): {' '.join(args[:3])}")
    return result.stdout.strip()


def _tool_paths() -> tuple[Path, Path]:
    return Path(_uv_output(["uv", "tool", "dir"])), Path(_uv_output(["uv", "tool", "dir", "--bin"]))


def _uv_failure(
    action: str, result: subprocess.CompletedProcess[str], plan: InstallPlan
) -> RuntimeError:
    stderr = result.stderr or ""
    if "No solution found" in stderr or "No matching distribution" in stderr:
        names = sorted({Requirement(item).name for item in plan.requirements})
        missing = next(
            (
                name
                for name in names
                if re.search(
                    rf"\b{re.escape(name)}\b was not found in the package registry",
                    stderr,
                    flags=re.IGNORECASE,
                )
            ),
            None,
        )
        reason = (
            f"dependency resolution failed: {missing} was not found in the package registry"
            if missing
            else f"dependency resolution failed; declared dependencies: {', '.join(names) or '<none>'}"
        )
    elif "Permission denied (publickey)" in stderr or "authentication failed" in stderr.lower():
        reason = "Git source authentication failed; check SSH credentials"
    elif "Distribution not found at:" in stderr:
        reason = "locked source artifact is unavailable; verify source paths and uv.lock"
    elif "network" in stderr.lower() or "offline" in stderr.lower():
        reason = "network or offline package availability failed"
    else:
        reason = "uv failed; stderr withheld because it may contain credentials"
    return RuntimeError(
        f"uv {action} failed ({result.returncode}) for {plan.distribution}: {reason}."
    )


def install_wheel(
    plan: InstallPlan,
    *,
    local_wheels: tuple[Path, ...] = (),
    requirements: Path | None = None,
    run: Callable[..., subprocess.CompletedProcess[str]] = subprocess.run,
) -> None:
    if shutil.which("uv") is None:
        raise RuntimeError("uv is required for application toolbox installation.")
    tool_dir, bin_dir = _tool_paths()
    if (tool_dir / plan.distribution).exists() or (tool_dir / plan.distribution).is_symlink():
        raise FileExistsError(f"uv tool '{plan.distribution}' is already installed.")
    for script in plan.scripts:
        executable = bin_dir / (script + (".exe" if os.name == "nt" else ""))
        if executable.exists() or executable.is_symlink():
            raise FileExistsError(f"uv tool executable '{script}' already exists.")
    result = run(
        [
            "uv",
            "tool",
            "install",
            wheel_requirement(plan.wheel, plan.extras),
            *(item for wheel in local_wheels for item in ("--with", str(wheel))),
            *(["--with-requirements", str(requirements)] if requirements else []),
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    if result.returncode:
        raise _uv_failure("tool install", result, plan)


class InstallContext:
    """Core-owned installation and installed-app services passed to providers."""

    def require(self, app: str, interface: str | None = None) -> Any:
        from stackemic.runtime.application_service.app_registry import (
            load_adapter_applications,
            resolve_app,
        )
        from stackemic.runtime.application_service.paths import development_runtime_profile

        from .management import _state

        # A source checkout has no managed installation: its environment runs it.
        if development_runtime_profile(app) is None:
            _state(app)
        owner = resolve_app(app)
        surfaces = load_adapter_applications(app, owner)
        if interface is not None and not any(item.interface_name == interface for item in surfaces):
            raise LookupError(f"Installed app '{app}' has no '{interface}' adapter surface.")
        return owner

    def runtime(self, app: str, interface: str) -> Any:
        from stackemic.runtime.application_service import ApplicationRuntimeClient

        self.require(app, interface)
        runtime = ApplicationRuntimeClient(app_name=app)
        runtime.ensure_running()
        return runtime

    def asgi_listeners(self, app: str) -> list[dict[str, object]]:
        from stackemic.runtime.application_service import ApplicationRuntimeClient

        self.require(app)
        return ApplicationRuntimeClient(app_name=app).asgi_listeners()

    def install(
        self,
        project: Path,
        *,
        interface: str,
        surface: str | None,
        script_target: str,
    ) -> InstallPlan:
        return build_project_wheel(
            project, script_target=script_target, interface=interface, surface=surface
        )


def build_project_wheel(
    project: Path,
    *,
    script_target: str,
    interface: str,
    surface: str | None = None,
    run: Callable[..., subprocess.CompletedProcess[str]] = subprocess.run,
) -> InstallPlan:
    """Build, inspect, install and verify a fresh wheel before discarding it."""
    with tempfile.TemporaryDirectory(prefix="stackemic-wheel-") as temporary:
        result = build_clean_wheel(project, Path(temporary), run)
        if result.returncode:
            raise RuntimeError(f"uv build failed ({result.returncode}) for {project}.")
        wheels = list(Path(temporary).glob("*.whl"))
        if len(wheels) != 1:
            raise ValueError(f"Expected one fresh wheel for {project}; found {len(wheels)}.")
        plan = plan_install(
            wheels[0],
            interface,
            surface,
            script_target=script_target,
            extras=selected_extras(),
        )
        require_project_payload_layout(project, plan)
        from .management import _save, _state

        try:
            existing = _state(plan.application)
        except LookupError:
            existing = None
        if existing is not None:
            if (
                existing["distribution"] != plan.distribution
                or Path(existing["project"]).resolve() != project.resolve()
                or existing.get("version") != plan.version
                or (plan.extras and set(existing.get("extras", ())) != set(plan.extras))
            ):
                raise FileExistsError(
                    "Installed app identity, source, or version differs; use tool upgrade."
                )
            installed = replace(plan, extras=tuple(existing.get("extras", ())))
            verify_installed(installed)
            return installed
        sources = prepare_install_sources(
            project, plan.distribution, Path(temporary) / "sources", extras=plan.extras, run=run
        )
        install_verified(plan, local_wheels=sources.local_wheels, requirements=sources.requirements)
        try:
            _save(
                plan,
                project,
                wheels[0],
                local_wheels=sources.local_wheels,
                requirements=sources.requirements,
            )
        except Exception as exc:
            try:
                _uv_output(["uv", "tool", "uninstall", plan.distribution])
            except Exception as cleanup_exc:
                raise RuntimeError(
                    f"Install metadata failed ({type(exc).__name__}); "
                    f"cleanup failed ({type(cleanup_exc).__name__})."
                ) from exc
            raise
        return plan


def require_project_payload_layout(project: Path, plan: InstallPlan) -> None:
    """Reject a built wheel whose payload misses project code that the app imports."""

    prefix = f"{PAYLOAD_DIRECTORY}/{application_payload_key(plan.distribution, plan.application)}/"
    shipped: set[str] = set()
    for name, _digest in plan.payload_hashes:
        relative = name.removeprefix(prefix)
        if relative != name and "/" not in relative and relative.endswith(".py"):
            shipped.add(relative.removesuffix(".py"))
    require_application_layout(project, shipped=shipped)


def _installed_paths(plan: InstallPlan) -> tuple[Path, Path]:
    tool_dir, bin_dir = _tool_paths()
    environment = tool_dir / plan.distribution
    python = environment / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
    executable = bin_dir / (plan.executable + (".exe" if os.name == "nt" else ""))
    own_script = environment / ("Scripts" if os.name == "nt" else "bin") / executable.name
    if not python.is_file() or not executable.is_file() or not own_script.is_file():
        raise LookupError(
            f"uv tool '{plan.distribution}' has no interpreter or executable in {tool_dir}."
        )
    for script in plan.scripts:
        published = bin_dir / (script + (".exe" if os.name == "nt" else ""))
        own = environment / ("Scripts" if os.name == "nt" else "bin") / published.name
        if not published.is_file() or not own.is_file():
            raise LookupError(f"uv tool executable '{script}' is missing from {plan.distribution}.")
        if published.resolve() != own.resolve() and published.read_bytes() != own.read_bytes():
            raise LookupError(
                f"uv tool executable '{script}' does not belong to {plan.distribution}."
            )
    return python, executable


class ProbeProtocolError(RuntimeError):
    """The installed tool's probe does not accept this installer's request."""


def verify_installed(
    plan: InstallPlan,
    *,
    installed_python: Path | None = None,
    run: Callable[..., subprocess.CompletedProcess[str]] = subprocess.run,
) -> None:
    python = installed_python if installed_python is not None else _installed_paths(plan)[0]
    request = {
        "protocol": PROBE_PROTOCOL,
        "application": plan.application,
        "interface": plan.interface,
        "surface": plan.surface or "",
        "export_names": list(plan.export_names),
        "executable": plan.executable,
        "distribution_name": plan.distribution,
        "version": plan.version,
        "script_target": plan.script_target,
        "payload_hashes": dict(plan.payload_hashes),
        "scripts": dict(plan.script_entries),
        "requirements": list(plan.requirements),
        "extras": list(plan.extras),
    }
    with tempfile.TemporaryDirectory(prefix="stackemic-probe-") as neutral:
        result = run(
            [str(python), "-I", "-m", "stackemic.tooling.toolbox.probe"],
            input=json.dumps(request),
            cwd=Path(neutral),
            capture_output=True,
            text=True,
            check=False,
        )
    if not result.returncode:
        return
    error: type[RuntimeError] = RuntimeError
    if result.returncode == PROBE_PROTOCOL_EXIT:
        # The probe rejected the request before it imported the application.
        error, reason = ProbeProtocolError, PROBE_PROTOCOL_DIFFERS
    else:
        # Only relay controlled probe reasons. Native application output can contain secrets.
        reason = next(
            (
                line.removeprefix(PROBE_ERROR_PREFIX)
                for line in (result.stderr or "").splitlines()
                if line.startswith(PROBE_ERROR_PREFIX)
                and line.removeprefix(PROBE_ERROR_PREFIX) in _SAFE_PROBE_REASONS
            ),
            "probe unavailable",
        )
    raise error(
        f"Installed probe failed for {plan.wheel} "
        f"({plan.application}.{plan.interface}.{plan.surface or '<sole export>'}) "
        f"in uv tool '{plan.distribution}' ({python}); exit {result.returncode}: {reason}."
    )


_SAFE_PROBE_REASONS = frozenset(
    {
        "private payload missing",
        "private payload file list differs from built wheel",
        "private payload has missing or undeclared files",
        "private payload file missing or unsafe",
        "private payload hash differs from built wheel",
        "distribution differs from built wheel",
        "distribution version differs from built wheel",
        "executable target differs from built wheel",
        "adapter export has wrong owner or target",
        "no unique registered requested surface",
        "console scripts differ from built wheel",
        "installed dependency missing or incompatible",
        "LookupError",
        "ValueError",
        "TypeError",
        "ImportError",
        "OSError",
        "KeyError",
    }
)


def install_verified(
    plan: InstallPlan,
    *,
    local_wheels: tuple[Path, ...] = (),
    requirements: Path | None = None,
    install: Callable[[], None] | None = None,
    probe: Callable[[], None] | None = None,
    remove: Callable[[str], None] | None = None,
) -> None:
    installer = (
        install
        if install is not None
        else lambda: install_wheel(plan, local_wheels=local_wheels, requirements=requirements)
    )
    verifier = probe if probe is not None else lambda: verify_installed(plan)

    def uninstall(distribution: str) -> None:
        _uv_output(["uv", "tool", "uninstall", distribution])

    cleanup = remove if remove is not None else uninstall
    installer()
    try:
        verifier()
    except Exception as exc:
        try:
            cleanup(plan.distribution)
        except Exception as cleanup_exc:
            raise RuntimeError(
                f"Installed probe failed: {exc}; cleanup failed: {cleanup_exc}"
            ) from exc
        raise
