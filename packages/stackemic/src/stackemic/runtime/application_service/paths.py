"""Filesystem identity for one persistent installed-application runtime."""

from __future__ import annotations

import functools
import hashlib
import os
import re
import stat
import sys
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from importlib import metadata
from pathlib import Path
from typing import Any

from .errors import ApplicationRuntimeError

ISOLATED_RUNTIME_ROOT_ENVIRONMENT_KEY = "STACKEMIC_ISOLATED_RUNTIME_ROOT"
RUNTIME_PROFILE_ENVIRONMENT_KEY = "STACKEMIC_RUNTIME_PROFILE"
DEFAULT_RUNTIME_PROFILE = "default"
_selected_profiles: ContextVar[tuple[tuple[str, str | None], ...]] = ContextVar(
    "stackemic_selected_runtime_profiles", default=()
)
_RUNTIME_PROFILE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,63}")


class IsolatedRuntimeRootError(ApplicationRuntimeError):
    """The isolated runtime root is not an absolute private directory of this user.

    It is a runtime control error, so every launcher reports it as a usage error.
    """


class RuntimeProfileError(ApplicationRuntimeError):
    """The selected runtime profile is not a valid name."""


def runtime_profile(app_name: str) -> str | None:
    """Return the runtime profile of ``app_name`` in this process, or ``None`` for the default.

    ``STACKEMIC_RUNTIME_PROFILE`` selects a profile; its value ``default`` selects the
    default runtime. Without it, an app that this environment installs in editable mode
    runs from a source checkout and gets the development profile of that checkout, so
    each checkout runs its own runtime beside the installed app and beside the other
    checkouts.
    """

    value = os.environ.get(RUNTIME_PROFILE_ENVIRONMENT_KEY)
    if value is not None:
        return selected_runtime_profile(value, source=RUNTIME_PROFILE_ENVIRONMENT_KEY)
    for selected_app, profile in reversed(_selected_profiles.get()):
        if selected_app == app_name:
            return profile
    return development_runtime_profile(app_name)


@contextmanager
def select_runtime_profile(app_name: str, profile: str | None) -> Iterator[None]:
    """Use ``profile`` for ``app_name`` in this block, in place of the development profile.

    A process that controls an app of another environment uses it to reach the runtime
    of that environment. ``STACKEMIC_RUNTIME_PROFILE`` still wins, as it does in the
    process that starts the app.
    """

    if profile is not None:
        validate_runtime_profile(profile, source="runtime profile")
    token = _selected_profiles.set((*_selected_profiles.get(), (app_name, profile)))
    try:
        yield
    finally:
        _selected_profiles.reset(token)


def selected_runtime_profile(value: str, *, source: str) -> str | None:
    """Return the profile that ``value`` selects: ``None`` for ``default``, else the name.

    ``source`` names the origin of ``value`` in the error for an invalid name.
    """

    if value == DEFAULT_RUNTIME_PROFILE:
        return None
    return validate_runtime_profile(value, source=source)


@functools.lru_cache(maxsize=64)
def development_runtime_profile(app_name: str) -> str | None:
    """Return the development profile of the checkout that ``app_name`` runs from.

    ``None`` when this environment does not install the app in editable mode. The
    installed distributions of a process do not change while it runs, so the entry-point
    lookup runs once for each app.
    """

    # The registry and the artifact identity import the installed-app machinery; this
    # module stays importable without it.
    from .app_registry import InstalledAppNotFound, find_app_entry_point

    try:
        entry_point = find_app_entry_point(canonical_app_name(app_name))
    except InstalledAppNotFound:
        return None
    return _distribution_runtime_profile(getattr(entry_point, "dist", None))


def environment_runtime_profile(app_name: str, prefix: Path) -> str | None:
    """Return the development profile that ``app_name`` gets in the environment at ``prefix``.

    It reads the package metadata of that environment and runs none of its code. ``None``
    when the environment does not install the app in editable mode.
    """

    from .app_registry import APPLICATIONS_ENTRY_POINT_GROUP

    identity = canonical_app_name(app_name)
    folders = [*sorted(prefix.glob("lib/python*/site-packages")), prefix / "Lib" / "site-packages"]
    search_path = [str(folder) for folder in folders if folder.is_dir()]
    for distribution in metadata.distributions(path=search_path):
        if any(
            entry_point.group == APPLICATIONS_ENTRY_POINT_GROUP and entry_point.name == identity
            for entry_point in distribution.entry_points
        ):
            return _distribution_runtime_profile(distribution)
    return None


def _distribution_runtime_profile(distribution: Any) -> str | None:
    from .artifact import editable_recorded_root

    source_root = editable_recorded_root(distribution)
    if source_root is None:
        return None
    return checkout_runtime_profile(Path(os.path.realpath(source_root)))


def checkout_runtime_profile(source_root: Path) -> str:
    """Return the development profile of one resolved source root.

    The name shows the checkout folder (the nearest folder that holds ``.git``, else the
    source root) and ends with a digest of the source root, so two checkouts never share
    a profile. A removed checkout keeps its profile, so its runtime stays reachable.
    """

    digest = hashlib.sha256(str(source_root).encode("utf-8", "surrogatepass")).hexdigest()
    label = _checkout_label(source_root)
    profile = f"dev-{label}-{digest[:10]}" if label else f"dev-{digest[:10]}"
    return validate_runtime_profile(profile, source="development runtime profile")


def _checkout_label(source_root: Path) -> str:
    name = source_root.name
    for folder in (source_root, *source_root.parents):
        if os.path.lexists(folder / ".git"):
            name = folder.name
            break
    return re.sub(r"[^A-Za-z0-9_.-]+", "-", name).strip("-._")[:40].rstrip("-._")


def validate_runtime_profile(value: str, *, source: str) -> str:
    """Return ``value`` when it is a valid runtime profile name; ``source`` names its origin."""

    if value == DEFAULT_RUNTIME_PROFILE:
        raise RuntimeProfileError(
            f"{source} '{DEFAULT_RUNTIME_PROFILE}' selects the default runtime; "
            "it is not a profile name."
        )
    if _RUNTIME_PROFILE.fullmatch(value) is None:
        raise RuntimeProfileError(
            f"{source} must be 1 to 64 letters, digits, '.', '_', "
            f"or '-', starting with a letter or digit; received {value!r}."
        )
    return value


def canonical_app_name(app_name: str) -> str:
    """Validate the exact installed entry-point name used as runtime identity."""

    identity = str(app_name)
    if not identity or identity != identity.strip():
        raise ValueError(
            "app_name must be a canonical installed name without surrounding whitespace"
        )
    return identity


def _os_user_home() -> Path:
    """Return the account home independently of caller-provided cache variables."""

    if os.name == "posix":
        import pwd

        return Path(pwd.getpwuid(os.getuid()).pw_dir).resolve()
    return Path.home().resolve()


def isolated_runtime_root() -> Path | None:
    """Return the explicit isolated runtime root, or ``None`` for the account root.

    The root is a test isolation boundary, not a cache location: it must be an
    absolute, existing directory owned by this user and closed to group and
    other users. An unsafe value fails instead of falling back to the account
    runtime of an installed application.
    """

    value = os.environ.get(ISOLATED_RUNTIME_ROOT_ENVIRONMENT_KEY)
    if value is None:
        return None
    root = Path(value)
    if not value or not root.is_absolute():
        raise IsolatedRuntimeRootError(
            f"{ISOLATED_RUNTIME_ROOT_ENVIRONMENT_KEY} must be an absolute directory path; "
            f"received {value!r}."
        )
    try:
        info = root.lstat()
    except OSError as exc:
        raise IsolatedRuntimeRootError(
            f"{ISOLATED_RUNTIME_ROOT_ENVIRONMENT_KEY} must name an existing directory; "
            f"received {value!r}."
        ) from exc
    if stat.S_ISLNK(info.st_mode) or not stat.S_ISDIR(info.st_mode):
        raise IsolatedRuntimeRootError(
            f"{ISOLATED_RUNTIME_ROOT_ENVIRONMENT_KEY} must be a directory, "
            f"not a symbolic link or a file; received {value!r}."
        )
    if hasattr(os, "getuid") and info.st_uid != os.getuid():
        raise IsolatedRuntimeRootError(
            f"{ISOLATED_RUNTIME_ROOT_ENVIRONMENT_KEY} must be owned by this user; "
            f"received {value!r}."
        )
    if os.name != "nt" and info.st_mode & 0o077:
        raise IsolatedRuntimeRootError(
            f"{ISOLATED_RUNTIME_ROOT_ENVIRONMENT_KEY} must not be accessible by group "
            f"or other users; received {value!r}."
        )
    return root.resolve()


def runtime_home(app_name: str) -> Path:
    """Return the one runtime directory for an installed app and the profile of this process.

    It is the OS-user runtime directory, unless an isolated runtime root is set.
    """

    return profile_runtime_home(app_name, runtime_profile(app_name))


def profile_runtime_home(app_name: str, profile: str | None) -> Path:
    """Return the runtime directory for an installed app and one explicit runtime profile.

    ``None`` selects the default runtime. The profile of this process is not read.
    """

    identity = canonical_app_name(app_name)
    if profile is not None:
        validate_runtime_profile(profile, source="runtime profile")
    base = _runtime_cache_root() / "application-runtimes"

    key = identity if profile is None else f"{identity}\0{profile}"
    digest = hashlib.sha256(key.encode("utf-8")).hexdigest()[:16]
    slug = re.sub(r"[^A-Za-z0-9_.-]+", "-", identity).strip("-") or "app"
    slug = slug[:80] if profile is None else f"{slug[:80]}-{profile}"
    return base / f"{slug}-{digest}"


def _runtime_cache_root() -> Path:
    """Return the Stackemic cache of this OS user, or the isolated runtime root."""

    root = isolated_runtime_root()
    if root is not None:
        return root
    home = _os_user_home()
    if sys.platform == "darwin":
        return home / "Library" / "Caches" / "stackemic"
    if os.name == "nt":
        return home / "AppData" / "Local" / "stackemic" / "Cache"
    return home / ".cache" / "stackemic"


def _runtime_state_root() -> Path:
    """Return the Stackemic state of this OS user, or the isolated runtime root.

    State survives a cache cleanup. The path comes from the account home and never from the
    XDG variables: a supervisor and a client can have different ones.
    """

    root = isolated_runtime_root()
    if root is not None:
        return root
    home = _os_user_home()
    if sys.platform == "darwin":
        return home / "Library" / "Application Support" / "stackemic"
    if os.name == "nt":
        return home / "AppData" / "Local" / "stackemic" / "State"
    return home / ".local" / "state" / "stackemic"


def disabled_runtime_file(home: Path) -> Path:
    """Return the marker that keeps the runtime of ``home`` stopped.

    The name of the home identifies the application and the profile.
    """

    return _runtime_state_root() / "disabled-runtimes" / f"{home.name}.json"


def database_owner_lock_file(database: Path) -> Path:
    """Return the ownership lock of one SQLite database file, shared by every runtime profile.

    The key is the real path of the file, so a symbolic link and a relative path that name
    the same file give the same lock. The lock sits in the Stackemic cache of the OS user,
    outside every runtime home, so the runtimes of all profiles contend for it.
    """

    digest = hashlib.sha256(str(Path(database).resolve()).encode("utf-8")).hexdigest()[:32]
    return _runtime_cache_root() / "database-owners" / f"{digest}.lock"


def runtime_database_file(home: Path) -> Path:
    """The database file that the runtime of ``home`` owns while it runs."""

    return home / "database.json"


def service_info_file(home: Path) -> Path:
    return home / "service.json"


def service_lock_file(home: Path) -> Path:
    return home / "service.lock"


def lifecycle_lock_file(home: Path) -> Path:
    return home / "lifecycle.lock"


def startup_coordination_lock_file(home: Path) -> Path:
    return home / "startup.lock"


def startup_state_file(home: Path) -> Path:
    return home / "startup.json"


def maintenance_lock_file(home: Path) -> Path:
    return home / "maintenance.lock"


def service_log_file(home: Path) -> Path:
    return home / "service.log"


def client_log_file(home: Path) -> Path:
    """Return the log where runtime clients record refusals the service never sees."""

    return home / "client.log"


def service_endpoint_file(home: Path) -> Path:
    return home / "endpoint.json"


def startup_error_file(home: Path) -> Path:
    return home / "startup-error.json"


def startup_progress_file(home: Path) -> Path:
    return home / "startup-progress.json"


def runtime_generation_file(home: Path) -> Path:
    return home / "generation.json"


def supervisor_registration_file(home: Path) -> Path:
    return home / "supervisor.json"


def startup_request_file(home: Path) -> Path:
    return home / "startup-request.json"


__all__ = [
    "DEFAULT_RUNTIME_PROFILE",
    "ISOLATED_RUNTIME_ROOT_ENVIRONMENT_KEY",
    "IsolatedRuntimeRootError",
    "canonical_app_name",
    "checkout_runtime_profile",
    "client_log_file",
    "database_owner_lock_file",
    "development_runtime_profile",
    "disabled_runtime_file",
    "environment_runtime_profile",
    "isolated_runtime_root",
    "lifecycle_lock_file",
    "maintenance_lock_file",
    "profile_runtime_home",
    "runtime_database_file",
    "runtime_generation_file",
    "runtime_home",
    "select_runtime_profile",
    "selected_runtime_profile",
    "service_info_file",
    "service_lock_file",
    "service_log_file",
    "service_endpoint_file",
    "startup_coordination_lock_file",
    "startup_error_file",
    "startup_progress_file",
    "startup_request_file",
    "startup_state_file",
    "supervisor_registration_file",
    "validate_runtime_profile",
]
