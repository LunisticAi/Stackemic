"""Shared uv-tool lifecycle for one canonical application distribution."""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import subprocess
import tempfile
from pathlib import Path
from typing import Any, Callable, Iterator

from stackemic.tooling.trust import is_trusted

from .bootstrap import bootstrap_project_command
from .install import (
    InstallPlan,
    ProbeProtocolError,
    _installed_paths,
    _tool_paths,
    _uv_failure,
    install_verified,
    plan_install,
    require_project_payload_layout,
    selected_extras,
    verify_installed,
    wheel_requirement,
)
from .local_sources import build_clean_wheel, prepare_install_sources
from .state_store import relocate_record, state_root, write_record


def _state_root() -> Path:
    return state_root(_tool_paths()[0])


def _state_path(app: str) -> Path:
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]*", app) or app in {".", ".."}:
        raise ValueError("Invalid application name.")
    return _state_root() / f"{app}.json"


def _state(app: str) -> dict[str, Any]:
    path = _state_path(app)
    if path.is_symlink() or _state_root().is_symlink():
        raise ValueError("Managed uv-tool metadata path is unsafe.")
    try:
        record: dict[str, Any] = json.loads(path.read_text(encoding="utf-8"))
    except (FileNotFoundError, json.JSONDecodeError) as exc:
        raise LookupError(f"Application '{app}' has no managed uv-tool installation.") from exc
    if (
        not isinstance(record, dict)
        or record.get("application") != app
        or not all(
            isinstance(record.get(key), str)
            for key in ("distribution", "project", "wheel", "version")
        )
    ):
        raise ValueError(f"Application '{app}' has invalid install metadata.")
    surfaces = record.get("surfaces")
    if not isinstance(surfaces, list) or any(
        not isinstance(item, dict)
        or not isinstance(item.get("interface"), str)
        or not isinstance(item.get("name"), str)
        for item in surfaces
    ):
        raise ValueError(f"Application '{app}' has invalid surface metadata.")
    original = record
    record = relocate_record(record, _tool_paths()[0], path.parent)
    snapshot = Path(record["wheel"])
    if snapshot.parent != _state_root() or snapshot.is_symlink():
        raise ValueError("Managed uv-tool wheel path is unsafe.")
    local_wheels = record.get("local_wheels", [])
    if not isinstance(local_wheels, list) or any(
        not isinstance(wheel, str)
        or Path(wheel).parent.parent != _state_root()
        or not re.fullmatch(rf"{re.escape(app)}-local-[0-9a-f]{{16}}", Path(wheel).parent.name)
        or Path(wheel).parent.is_symlink()
        or Path(wheel).is_symlink()
        for wheel in local_wheels
    ):
        raise ValueError("Managed local wheel path is unsafe.")
    extras = record.get("extras", [])
    if not isinstance(extras, list) or not all(isinstance(item, str) for item in extras):
        raise ValueError("Managed extras are invalid.")
    locked = record.get("locked_requirements")
    digest = record.get("locked_requirements_hash")
    if (
        locked is not None
        and (
            not isinstance(locked, str)
            or not isinstance(digest, str)
            or not re.fullmatch(r"[0-9a-f]{64}", digest)
            or Path(locked) != _state_root() / f"{app}-locked-{digest[:16]}.txt"
            or Path(locked).is_symlink()
        )
    ) or (locked is None and digest is not None):
        raise ValueError("Managed locked dependency snapshot is unsafe.")
    hashes = record.get("local_wheel_hashes", {})
    if (
        not isinstance(hashes, dict)
        or set(hashes) != set(local_wheels)
        or any(
            not isinstance(value, str) or not re.fullmatch(r"[0-9a-f]{64}", value)
            for value in hashes.values()
        )
    ):
        raise ValueError("Managed local wheel hashes are invalid.")
    if record != original:
        write_record(path, record)
    return record


def _surfaces(app: str) -> list[dict[str, str]]:
    from stackemic.runtime.application_service.app_registry import (
        load_adapter_applications,
        resolve_app,
    )

    owner = resolve_app(app)
    surfaces = [
        {"interface": item.interface_name, "name": item.surface_name}
        for item in load_adapter_applications(app, owner)
    ]
    for name, output in getattr(owner, "outputs", {}).items():
        if (
            getattr(output, "is_primary", False)
            and getattr(output, "kind", None) == "asgi"
            and getattr(output, "adapter_name", None) in {"starlette", "fastapi"}
        ):
            surfaces.append({"interface": "http", "name": name})
        elif getattr(output, "adapter_name", None) == "swagger":
            surfaces.append({"interface": "swagger", "name": name})
    return sorted(surfaces, key=lambda item: (item["interface"], item["name"]))


def _save(
    plan: InstallPlan,
    project: Path,
    wheel: Path,
    *,
    local_wheels: tuple[Path, ...] = (),
    requirements: Path | None = None,
) -> None:
    root = _state_root()
    if root.is_symlink():
        raise ValueError("Managed uv-tool metadata path is unsafe.")
    root.mkdir(mode=0o700, exist_ok=True)
    destination = root / plan.wheel.name
    # Keep local dependency wheels for a deterministic rollback after source changes.
    digest = hashlib.sha256(
        b"".join(hashlib.sha256(item.read_bytes()).digest() for item in local_wheels)
    ).hexdigest()[:16]
    local_dir = root / f"{plan.application}-local-{digest}"
    if local_wheels:
        if local_dir.is_symlink():
            raise ValueError("Managed local wheel directory is unsafe.")
        local_dir.mkdir(mode=0o700, exist_ok=True)
        for item in local_wheels:
            shutil.copyfile(item, local_dir / item.name)
    saved_wheels = [str(local_dir / item.name) for item in local_wheels]
    locked_path = None
    locked_hash = None
    if requirements is not None:
        content = requirements.read_bytes()
        locked_hash = hashlib.sha256(content).hexdigest()
        locked_path = root / f"{plan.application}-locked-{locked_hash[:16]}.txt"
        if locked_path.is_symlink():
            raise ValueError("Managed locked dependency snapshot is unsafe.")
        if locked_path.exists():
            if hashlib.sha256(locked_path.read_bytes()).hexdigest() != locked_hash:
                raise ValueError("Managed locked dependency snapshot changed.")
        else:
            descriptor = os.open(locked_path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with os.fdopen(descriptor, "wb") as output:
                output.write(content)
    # Keep one rollback artifact; uv's receipt points at a temporary build path.
    pending_wheel = root / f".{plan.application}.whl.pending"
    shutil.copyfile(wheel, pending_wheel)
    data = {
        "application": plan.application,
        "distribution": plan.distribution,
        "project": str(project.resolve()),
        "wheel": str(destination),
        "version": plan.version,
        "extras": list(plan.extras),
        "surfaces": _surfaces(plan.application),
        "local_wheels": saved_wheels,
        "locked_requirements": str(locked_path) if locked_path is not None else None,
        "locked_requirements_hash": locked_hash,
        "local_wheel_hashes": {
            saved: hashlib.sha256(item.read_bytes()).hexdigest()
            for saved, item in zip(saved_wheels, local_wheels)
        },
    }
    pending_record = root / f".{plan.application}.json.pending"
    pending_record.write_text(json.dumps(data, sort_keys=True), encoding="utf-8")
    os.replace(pending_wheel, destination)
    os.replace(pending_record, _state_path(plan.application))


def _verified_requirements(record: dict[str, Any]) -> Path | None:
    raw = record.get("locked_requirements")
    if raw is None:
        return None
    path = Path(raw)
    if (
        not path.is_file()
        or hashlib.sha256(path.read_bytes()).hexdigest() != record["locked_requirements_hash"]
    ):
        raise LookupError("Locked dependency snapshot is missing or changed.")
    return path


def _verified_local_wheels(record: dict[str, Any]) -> tuple[Path, ...]:
    wheels = tuple(Path(item) for item in record["local_wheels"])
    if any(
        not item.is_file()
        or hashlib.sha256(item.read_bytes()).hexdigest() != record["local_wheel_hashes"][str(item)]
        for item in wheels
    ):
        raise LookupError("Local dependency wheel snapshot is missing or changed.")
    return wheels


def _build(project: Path, action: Callable[[InstallPlan, Path], int]) -> int:
    with tempfile.TemporaryDirectory(prefix="stackemic-wheel-") as temporary:
        result = build_clean_wheel(project, Path(temporary), subprocess.run)
        if result.returncode:
            raise RuntimeError(f"uv build failed ({result.returncode}) for {project}.")
        wheels = list(Path(temporary).glob("*.whl"))
        if len(wheels) != 1:
            raise ValueError(f"Expected one fresh wheel for {project}; found {len(wheels)}.")
        plan = plan_install(wheels[0], "app", extras=selected_extras())
        require_project_payload_layout(project, plan)
        return action(plan, wheels[0])


def plan(project: Path, *, extras: tuple[str, ...] = ()) -> int:
    resolved = project.expanduser().resolve()
    if not is_trusted(resolved):
        raise ValueError(f"project {resolved} is not trusted; run 'stackemic trust add {resolved}'")
    return bootstrap_project_command(project, ("core", "plan"), extras=extras)


def install(project: Path, *, extras: tuple[str, ...] = ()) -> int:
    return bootstrap_project_command(project, ("core", "install"), extras=extras)


def project_plan(project: Path) -> int:
    def show(plan: InstallPlan, _wheel: Path) -> int:
        from stackemic.runtime.application_service.app_registry import (
            load_adapter_applications,
            resolve_app,
        )

        owner = resolve_app(plan.application)
        published = load_adapter_applications(plan.application, owner)
        if len(published) != len(plan.export_names):
            raise ValueError("Project adapter exports differ from built wheel.")
        print(
            json.dumps(
                {
                    "application": plan.application,
                    "distribution": plan.distribution,
                    "version": plan.version,
                    "scripts": plan.scripts,
                    "surfaces": _surfaces(plan.application),
                },
                sort_keys=True,
            )
        )
        return 0

    return _build(project, show)


def project_install(project: Path) -> int:
    def apply(plan: InstallPlan, wheel: Path) -> int:
        _state_path(plan.application)
        sources = prepare_install_sources(
            project, plan.distribution, wheel.parent / "sources", extras=plan.extras
        )
        install_verified(plan, local_wheels=sources.local_wheels, requirements=sources.requirements)
        try:
            _save(
                plan,
                project,
                wheel,
                local_wheels=sources.local_wheels,
                requirements=sources.requirements,
            )
        except Exception as exc:
            cleanup = subprocess.run(
                ["uv", "tool", "uninstall", plan.distribution],
                capture_output=True,
                text=True,
                check=False,
            )
            if cleanup.returncode:
                raise RuntimeError(
                    f"Install metadata failed; cleanup failed ({cleanup.returncode})."
                ) from exc
            raise
        print(f"Installed {plan.application} ({plan.version}).")
        return 0

    return _build(project, apply)


def upgrade(app: str) -> int:
    record = _state(app)
    project = Path(record["project"])
    if not project.is_dir() or project.is_symlink():
        raise LookupError(f"Source project for '{app}' is unavailable.")
    return bootstrap_project_command(
        project, ("core", "upgrade", app), extras=tuple(record.get("extras", ()))
    )


def _upgrade_failure_reason(exc: Exception) -> str:
    """Relay controlled uv and probe failures; name any other exception by its type."""
    message = str(exc)
    if isinstance(exc, RuntimeError) and message.startswith(
        ("uv upgrade failed (", "Installed probe failed for")
    ):
        return message
    return type(exc).__name__


def project_upgrade(project: Path, app: str) -> int:
    record = _state(app)
    if Path(record["project"]).resolve() != project.resolve():
        raise ValueError("Upgrade source does not match the installed project.")

    def apply(plan: InstallPlan, wheel: Path) -> int:
        if plan.application != app or plan.distribution != record["distribution"]:
            raise ValueError("Upgrade changes installed application identity.")
        previous = Path(record["wheel"])
        if not previous.is_file():
            raise LookupError("Previous verified wheel is unavailable; upgrade aborted.")
        prior_plan = plan_install(previous, "app", extras=tuple(record.get("extras", ())))
        if prior_plan.application != app or prior_plan.distribution != plan.distribution:
            raise ValueError("Previous wheel identity differs from managed application.")
        try:
            verify_installed(prior_plan)
        except ProbeProtocolError as exc:
            selection = "".join(f" --extra {extra}" for extra in prior_plan.extras)
            raise RuntimeError(
                f"Installed '{app}' uses another toolbox probe protocol and cannot be "
                f"upgraded. Run `stackemic tool uninstall {app}`, then "
                f"`stackemic tool install {project}{selection}`."
            ) from exc
        prior_wheels = _verified_local_wheels(record)
        prior_requirements = _verified_requirements(record)
        _tool_dir, bin_dir = _tool_paths()
        for script in set(plan.scripts) - set(prior_plan.scripts):
            executable = bin_dir / (script + (".exe" if os.name == "nt" else ""))
            if executable.exists() or executable.is_symlink():
                raise FileExistsError(f"uv tool executable '{script}' already exists.")
        with tempfile.TemporaryDirectory(prefix="stackemic-rollback-") as temporary:
            rollback_wheel = Path(temporary) / previous.name
            shutil.copyfile(previous, rollback_wheel)
            sources = prepare_install_sources(
                project, plan.distribution, wheel.parent / "sources", extras=plan.extras
            )
            result = subprocess.run(
                [
                    "uv",
                    "tool",
                    "install",
                    "--reinstall",
                    wheel_requirement(wheel, plan.extras),
                    *(flag for wheel in sources.local_wheels for flag in ("--with", str(wheel))),
                    *(
                        ["--with-requirements", str(sources.requirements)]
                        if sources.requirements
                        else []
                    ),
                ],
                capture_output=True,
                text=True,
                check=False,
            )
            try:
                if result.returncode:
                    raise _uv_failure("upgrade", result, plan)
                verify_installed(plan)
                _save(
                    plan,
                    project,
                    wheel,
                    local_wheels=sources.local_wheels,
                    requirements=sources.requirements,
                )
            except Exception as exc:
                restored = subprocess.run(
                    [
                        "uv",
                        "tool",
                        "install",
                        "--reinstall",
                        wheel_requirement(rollback_wheel, prior_plan.extras),
                        *(flag for wheel in prior_wheels for flag in ("--with", str(wheel))),
                        *(
                            ["--with-requirements", str(prior_requirements)]
                            if prior_requirements
                            else []
                        ),
                    ],
                    capture_output=True,
                    text=True,
                    check=False,
                )
                if restored.returncode:
                    raise RuntimeError(
                        f"Upgrade failed; rollback failed ({restored.returncode})."
                    ) from exc
                shutil.copyfile(rollback_wheel, previous)
                reason = _upgrade_failure_reason(exc)
                try:
                    verify_installed(prior_plan)
                except Exception as restored_exc:
                    raise RuntimeError(
                        f"Upgrade failed ({reason}); previous wheel restored; restored install "
                        f"not verified ({_upgrade_failure_reason(restored_exc)})."
                    ) from exc
                raise RuntimeError(f"Upgrade failed ({reason}); previous wheel restored.") from exc
        if previous != Path(_state(app)["wheel"]):
            previous.unlink(missing_ok=True)
        if prior_wheels and set(prior_wheels) != set(
            Path(item) for item in _state(app)["local_wheels"]
        ):
            shutil.rmtree(prior_wheels[0].parent)
        if prior_requirements and str(prior_requirements) != _state(app)["locked_requirements"]:
            prior_requirements.unlink()
        print(f"Upgraded {app} ({plan.version}).")
        return 0

    return _build(project, apply)


def uninstall(app: str) -> int:
    record = _state(app)
    environment = _tool_paths()[0] / record["distribution"]
    if not environment.is_dir() or environment.is_symlink():
        raise LookupError(f"uv tool for '{app}' is missing; no files removed.")
    result = subprocess.run(
        ["uv", "tool", "uninstall", record["distribution"]],
        capture_output=True,
        text=True,
        check=False,
    )
    if result.returncode:
        raise RuntimeError(f"uv tool uninstall failed ({result.returncode}).")
    _state_path(app).unlink()
    Path(record["wheel"]).unlink(missing_ok=True)
    if record.get("local_wheels"):
        shutil.rmtree(Path(record["local_wheels"][0]).parent)
    if record.get("locked_requirements"):
        Path(record["locked_requirements"]).unlink(missing_ok=True)
    print(f"Uninstalled {app}.")
    return 0


def _installed_records() -> Iterator[tuple[str, dict[str, Any]]]:
    """Each managed app whose uv tool environment exists, with its record."""
    root = _state_root()
    for path in sorted(root.glob("*.json")) if root.is_dir() else ():
        try:
            record = _state(path.stem)
            if (_tool_paths()[0] / record["distribution"]).is_dir():
                yield path.stem, record
        except (LookupError, ValueError):
            continue


def installed_applications(interface: str | None = None) -> tuple[str, ...]:
    """The names of the installed apps, or of those with a surface of ``interface``."""
    return tuple(
        app
        for app, record in _installed_records()
        if interface is None or any(item["interface"] == interface for item in record["surfaces"])
    )


def list_installed() -> int:
    for app, record in _installed_records():
        surfaces = ", ".join(f"{item['interface']}:{item['name']}" for item in record["surfaces"])
        print(f"{app}\t{record.get('version', '<unknown>')}\t{surfaces}")
    return 0


def _python(app: str) -> Path:
    record = _state(app)
    environment = _tool_paths()[0] / str(record["distribution"])
    python = environment / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
    if environment.is_symlink() or not python.is_file():
        raise LookupError(f"Installed interpreter for '{app}' is missing or unsafe.")
    return python


def doctor(app: str) -> int:
    record = _state(app)
    wheel = Path(record["wheel"])
    if not wheel.is_file() or wheel.is_symlink():
        raise LookupError("Verified wheel snapshot is unavailable.")
    plan = plan_install(wheel, "app")
    if (
        plan.application != app
        or plan.distribution != record["distribution"]
        or plan.version != record["version"]
    ):
        raise ValueError("Installed application identity or version changed.")
    _verified_local_wheels(record)
    _verified_requirements(record)
    python, _ = _installed_paths(plan)
    verify_installed(plan, installed_python=python)
    print(f"{app}: exports, executables and payload verified ({plan.version}).")
    return 0


def run_installed_output(
    app: str, group: str, operation: str, args: list[str]
) -> subprocess.CompletedProcess[str]:
    """Run one adapter command in the app's tool environment and capture its output."""
    python = _python(app)
    with tempfile.TemporaryDirectory(prefix="stackemic-tool-command-") as neutral:
        return subprocess.run(
            [
                str(python),
                "-I",
                "-m",
                "stackemic.tooling.toolbox.cli",
                group,
                operation,
                app,
                *args,
            ],
            cwd=neutral,
            capture_output=True,
            text=True,
            check=False,
        )


def run_installed(app: str, group: str, operation: str, args: list[str]) -> int:
    python = _python(app)
    with tempfile.TemporaryDirectory(prefix="stackemic-tool-command-") as neutral:
        result = subprocess.run(
            [
                str(python),
                "-I",
                "-m",
                "stackemic.tooling.toolbox.cli",
                group,
                operation,
                app,
                *args,
            ],
            cwd=neutral,
            check=False,
        )
    return result.returncode
