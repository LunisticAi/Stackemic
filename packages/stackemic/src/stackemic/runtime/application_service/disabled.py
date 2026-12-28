"""The persistent marker that keeps one application runtime stopped until a user enables it.

The marker belongs to one application and one runtime profile. It exists outside the runtime
home, because the home is in the cache of the OS user and a cache cleanup must not enable an
application. A marker that cannot be read counts as disabled.
"""

from __future__ import annotations

import json
import math
import shlex
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from stackemic.security.files import read_private_file, write_private_text

from .errors import ApplicationRuntimeStartupError
from .paths import canonical_app_name, disabled_runtime_file, profile_runtime_home

APPLICATION_RUNTIME_DISABLED = "application_runtime_disabled"
MAX_REASON_CHARACTERS = 500
_DISABLED_BY_USER = "user"
_SOURCE = "stackemic-application-runtime"
_FIELDS = frozenset({"source", "app_name", "reason", "disabled_at", "disabled_by"})
_MAX_BYTES = 16 * 1024
_READ_ATTEMPTS = 3


@dataclass(frozen=True)
class DisabledRuntime:
    """Why, since when, and by whom one application runtime is disabled.

    ``error`` says why the marker cannot be read; the other details are then ``None``.
    """

    app_name: str
    profile: str | None
    marker: Path
    reason: str | None = None
    disabled_at: float | None = None
    disabled_by: str | None = None
    error: str | None = None

    def as_payload(self) -> dict[str, Any]:
        return {
            "reason": self.reason,
            "disabled_at": self.disabled_at,
            "disabled_by": self.disabled_by,
            "marker": str(self.marker),
            "error": self.error,
        }

    def enable_command(self) -> str:
        command = ["stackemic", "runtime", "enable", self.app_name]
        if self.profile is not None:
            command += ["--profile", self.profile]
        return shlex.join(command)

    def message(self) -> str:
        """The refusal that people and agents read, with its code for text-only launchers."""

        prefix = f"{APPLICATION_RUNTIME_DISABLED}: Application '{self.app_name}' is disabled"
        if self.error is not None:
            first = f"{prefix}: its marker {self.marker} is not valid ({self.error})."
        else:
            since = time.strftime("%Y-%m-%d %H:%M", time.localtime(self.disabled_at))
            first = f"{prefix} since {since}" + (f": {self.reason}." if self.reason else ".")
        if self.disabled_by == _DISABLED_BY_USER:
            first += "\nA user disabled it. An agent must report this and must not enable it."
        return f"{first}\nTo enable it, run: {self.enable_command()}"


class ApplicationRuntimeDisabled(ApplicationRuntimeStartupError):
    """The application is disabled: no client and no supervisor starts it until it is enabled."""

    retryable = False

    def __init__(self, disabled: DisabledRuntime) -> None:
        super().__init__(
            APPLICATION_RUNTIME_DISABLED,
            disabled.message(),
            status="disabled",
            evidence={"disabled": disabled.as_payload(), "profile": disabled.profile},
        )
        self.disabled = disabled


def read_disabled_runtime(app_name: str, profile: str | None) -> DisabledRuntime | None:
    """Return the marker of one runtime profile, or ``None`` when the application is enabled."""

    identity = canonical_app_name(app_name)
    marker = disabled_runtime_file(profile_runtime_home(identity, profile))
    error = "it cannot be read"
    for _attempt in range(_READ_ATTEMPTS):
        try:
            marker.lstat()
        except FileNotFoundError:
            return None
        except OSError as exc:
            error = type(exc).__name__
            break
        try:
            raw = read_private_file(marker, max_bytes=_MAX_BYTES, subject="disabled application")
        except (OSError, RuntimeError) as exc:
            # An enable or a second disable can replace the file during the read: look again.
            error = str(exc)
            continue
        details = _parse(raw, identity)
        if details is not None:
            return DisabledRuntime(identity, profile, marker, **details)
        error = "its content is not a marker of this application"
        break
    return DisabledRuntime(identity, profile, marker, error=error)


def raise_if_disabled(app_name: str, profile: str | None) -> None:
    disabled = read_disabled_runtime(app_name, profile)
    if disabled is not None:
        raise ApplicationRuntimeDisabled(disabled)


def write_disabled_runtime(
    app_name: str, profile: str | None, *, reason: str | None
) -> tuple[DisabledRuntime, bool]:
    """Disable one runtime profile; return its marker and whether this call changed it.

    An application that is already disabled keeps its date, and keeps its reason unless this
    call gives one.
    """

    identity = canonical_app_name(app_name)
    reason = _printable_line(reason)
    previous = read_disabled_runtime(identity, profile)
    known = previous if previous is not None and previous.error is None else None
    disabled = DisabledRuntime(
        identity,
        profile,
        disabled_runtime_file(profile_runtime_home(identity, profile)),
        reason=reason if reason is not None or known is None else known.reason,
        disabled_at=time.time() if known is None else known.disabled_at,
        disabled_by=_DISABLED_BY_USER,
    )
    if disabled == previous:
        return disabled, False
    disabled.marker.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    write_private_text(
        disabled.marker,
        json.dumps(
            {
                "source": _SOURCE,
                "app_name": identity,
                "reason": disabled.reason,
                "disabled_at": disabled.disabled_at,
                "disabled_by": disabled.disabled_by,
            },
            sort_keys=True,
        ),
    )
    return disabled, True


def remove_disabled_runtime(app_name: str, profile: str | None) -> bool:
    """Enable one runtime profile; return whether it was disabled."""

    try:
        disabled_runtime_file(profile_runtime_home(app_name, profile)).unlink()
    except FileNotFoundError:
        return False
    return True


def _printable_line(reason: str | None) -> str | None:
    if reason is None:
        return None
    line = "".join(character for character in " ".join(reason.split()) if character.isprintable())
    if len(line) > MAX_REASON_CHARACTERS:
        raise ValueError(f"The reason must have at most {MAX_REASON_CHARACTERS} characters.")
    return line or None


def _parse(raw: bytes, app_name: str) -> dict[str, Any] | None:
    try:
        payload = json.loads(raw.decode("utf-8"))
    except ValueError:
        return None
    if not isinstance(payload, dict) or set(payload) != _FIELDS:
        return None
    reason, disabled_at = payload["reason"], payload["disabled_at"]
    disabled_by = payload["disabled_by"]
    if (
        payload["source"] != _SOURCE
        or payload["app_name"] != app_name
        or not (reason is None or isinstance(reason, str))
        or not isinstance(disabled_by, str)
        or not disabled_by
        or not _is_time(disabled_at)
    ):
        return None
    return {"reason": reason, "disabled_at": float(disabled_at), "disabled_by": disabled_by}


def _is_time(value: Any) -> bool:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return False
    try:
        time.localtime(value)
    except (OverflowError, OSError, ValueError):
        return False
    return math.isfinite(value) and value > 0


__all__ = [
    "APPLICATION_RUNTIME_DISABLED",
    "MAX_REASON_CHARACTERS",
    "ApplicationRuntimeDisabled",
    "DisabledRuntime",
    "raise_if_disabled",
    "read_disabled_runtime",
    "remove_disabled_runtime",
    "write_disabled_runtime",
]
