"""Runtime operations that adapter toolbox commands share.

Adapters publish client configurations that start an installed application
runtime under a named profile. They reach the runtime service through this module,
because an adapter package imports the runtime service only from its launcher.
"""

from __future__ import annotations

import os
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from stackemic.runtime.application_service import paths
from stackemic.runtime.application_service.environment_file import (
    forget_environment_file,
    store_environment_file,
    stored_environment,
    stored_environment_file,
)
from stackemic.runtime.application_service.supervision import read_environment_file


def supervised_profile_environment(app: str, profile: str) -> dict[str, str]:
    """Return the client environment that selects a supervised runtime profile.

    The profile must be valid and already registered with the supervisor, so the
    runtime starts with its registered environment and not with the environment
    of the client that launches it.
    """
    selected = paths.selected_runtime_profile(profile, source="--profile")
    # The runtime start validates the registration itself; here it only has to exist.
    registration = paths.supervisor_registration_file(paths.profile_runtime_home(app, selected))
    if not os.path.lexists(registration):
        raise LookupError(
            f"Runtime profile '{profile}' of app '{app}' has no supervisor registration. "
            f"Run 'stackemic runtime service install {app} --profile {profile}' first, so "
            "that the runtime starts with its registered environment and not with the "
            "environment of the MCP client."
        )
    return {paths.RUNTIME_PROFILE_ENVIRONMENT_KEY: profile}


@contextmanager
def supervised_profile(app: str, profile: str | None) -> Iterator[dict[str, str]]:
    """Select the supervised ``profile`` for this block and yield the client environment of it.
    Without a profile, the block changes nothing."""
    if profile is None:
        yield {}
        return
    if is_checkout(app):
        raise ValueError("A checkout has its own runtime profile.")
    environment = supervised_profile_environment(app, profile)
    key = paths.RUNTIME_PROFILE_ENVIRONMENT_KEY
    before = os.environ.get(key)
    os.environ[key] = profile
    try:
        yield environment
    finally:
        if before is None:
            os.environ.pop(key, None)
        else:
            os.environ[key] = before


def is_checkout(app: str) -> bool:
    """True when this environment installs ``app`` in editable mode, from its source checkout."""
    return paths.development_runtime_profile(app) is not None


def runtime_name(app: str) -> str:
    """The name of the runtime folder: one for each checkout and profile of an app."""
    return paths.runtime_home(app).name


def environment_path(app: str) -> Path | None:
    """The stored environment file of ``app``."""
    return stored_environment_file(paths.runtime_home(app))


def apply_environment(app: str, file: Path | None = None) -> None:
    """Set the variables of ``file``, or of the stored file, before the app is imported."""
    values = (
        stored_environment(app, paths.runtime_home(app))
        if file is None
        else read_environment_file(file)
    )
    values.pop(paths.RUNTIME_PROFILE_ENVIRONMENT_KEY, None)
    os.environ.update(values)


def store_environment(app: str, file: Path | None) -> None:
    """Remember ``file`` for the runtime of ``app``; ``None`` forgets the stored one."""
    home = paths.runtime_home(app)
    if file is None:
        forget_environment_file(home)
    else:
        store_environment_file(home, file)


def has_login_service(app: str) -> bool:
    return os.path.lexists(paths.supervisor_registration_file(paths.runtime_home(app)))


def is_running(app: str) -> bool:
    """True when the runtime of ``app`` runs. Starts nothing."""
    from stackemic.runtime.application_service import (
        ApplicationRuntimeClient,
        ApplicationRuntimeError,
    )

    # Without service metadata no runtime runs, and an observation would create its lock file.
    if not paths.service_info_file(paths.runtime_home(app)).exists():
        return False
    try:
        return ApplicationRuntimeClient(app_name=app).observe(timeout_seconds=2.0).lock_held
    except ApplicationRuntimeError:
        return False


def credential_days(instance: Any, server: str) -> int | None:
    """The life of a credential of ``server``; ``None`` for its own ``credential=`` function."""
    from stackemic.runtime.application_service.credentials import credential_lifetime

    lifetime = credential_lifetime(instance, server)
    return None if lifetime is None else lifetime.days


def credential_conflict(exc: Exception) -> str | None:
    """The message for a runtime that cannot issue the credential, with both fixes."""
    from stackemic.runtime.application_service import ApplicationRuntimeConflict

    if not isinstance(exc, ApplicationRuntimeConflict) or "credential" not in str(exc):
        return None
    return (
        f"{exc} Pass credential=... to api.fastmcp.server(...), or open the endpoints with "
        'access="public".'
    )


__all__ = [
    "apply_environment",
    "credential_conflict",
    "credential_days",
    "environment_path",
    "has_login_service",
    "is_checkout",
    "is_running",
    "runtime_name",
    "store_environment",
    "supervised_profile",
    "supervised_profile_environment",
]
