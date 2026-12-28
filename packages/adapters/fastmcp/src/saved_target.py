"""The saved runtime target of one installed MCP server, for the native relay.

The resolver writes it after a successful resolution. The next relay connects to the running
runtime from it, without a Python process, while the installation, the application context
file, and the runtime stay the same. It holds no runtime token and no application credential:
the relay reads them from the files that own them.
"""

from __future__ import annotations

import json
import os
import tempfile
import time
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlsplit

from stackemic.adapters.sdk import APPLICATION_CONTEXT_ENVIRONMENT_KEYS
from stackemic.core.contracts.workspace import DEFAULT_WORKSPACE_PATH_HEADER
from stackemic.runtime.application_service import (
    MCPRuntimeTarget,
    application_installation_states,
    path_state,
    service_info_file,
)
from stackemic.security.files import read_private_file

SAVED_TARGET_VERSION = 1
_MAX_SERVICE_INFO_BYTES = 64 * 1024
_UNUSED_TARGET_SECONDS = 30 * 24 * 60 * 60
_ARTIFACT_HEADER = "x-stackemic-artifact-identity"
_TOKEN_HEADER = "x-stackemic-runtime-token"


@dataclass(frozen=True)
class ObservedInstallation:
    """What a resolution depends on, observed before the resolution reads it.

    A change during the resolution then makes the saved target stale. It never makes an old
    result look current.
    """

    states: Mapping[str, str]
    context_file: str | None


def observe_installation(
    app_name: str, *, environ: Mapping[str, str] | None = None
) -> ObservedInstallation | None:
    """Observe the installation of ``app_name``, or return ``None`` when no target can be saved.

    A context from an inherited descriptor belongs to one process, and a relative context
    path depends on the working directory.
    """

    environment = os.environ if environ is None else environ
    file_key, descriptor_key = APPLICATION_CONTEXT_ENVIRONMENT_KEYS
    context_file = str(environment.get(file_key, "") or "").strip()
    if str(environment.get(descriptor_key, "") or "").strip():
        return None
    if context_file and not os.path.isabs(context_file):
        return None
    try:
        states = application_installation_states(app_name)
        if context_file:
            states[context_file] = path_state(context_file)
    except (OSError, RuntimeError):
        # The resolution itself reports a broken installation.
        return None
    return ObservedInstallation(states=states, context_file=context_file or None)


def save_target(
    path: Path,
    *,
    server: str,
    target: MCPRuntimeTarget,
    runtime_home: Path,
    installation: ObservedInstallation,
) -> bool:
    """Write the saved target. Return ``False`` when the runtime moved or the write failed.

    A session works without a saved target, so a failed write is not an error.
    """

    service_file = service_info_file(runtime_home)
    try:
        service_state = path_state(service_file)
        service = json.loads(
            read_private_file(
                service_file,
                max_bytes=_MAX_SERVICE_INFO_BYTES,
                subject="application runtime service metadata",
            )
        )
        if service.get("runtime_id") != target.runtime_id:
            return False
        _write_private(
            path,
            {
                "version": SAVED_TARGET_VERSION,
                "server": server,
                "auth_contract": target.auth_contract,
                "runtime_id": target.runtime_id,
                "artifact_identity": target.artifact_identity,
                "request_timeout_seconds": target.request_timeout_seconds,
                "endpoint_path": urlsplit(target.url).path,
                "headers": {_ARTIFACT_HEADER: target.headers[_ARTIFACT_HEADER]},
                "token_header": _TOKEN_HEADER,
                "workspace_header": DEFAULT_WORKSPACE_PATH_HEADER,
                "service_file": str(service_file),
                "context_file": installation.context_file,
                "states": {**installation.states, str(service_file): service_state},
            },
        )
    except (OSError, RuntimeError, ValueError, KeyError, AttributeError):
        return False
    return True


def _write_private(path: Path, payload: Mapping[str, object]) -> None:
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    _remove_unused(path.parent)
    # ``mkstemp`` creates the file with mode 0600.
    descriptor, temporary = tempfile.mkstemp(prefix=f".{path.name}.", dir=path.parent)
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
            json.dump(payload, handle, separators=(",", ":"))
        os.replace(temporary, path)
    except BaseException:
        Path(temporary).unlink(missing_ok=True)
        raise


def _remove_unused(folder: Path) -> None:
    """Remove the targets of installations that no relay resolved again for a long time."""

    oldest = time.time() - _UNUSED_TARGET_SECONDS
    for candidate in folder.iterdir():
        try:
            if candidate.is_file() and candidate.stat().st_mtime < oldest:
                candidate.unlink()
        except FileNotFoundError:
            continue


__all__ = ["ObservedInstallation", "SAVED_TARGET_VERSION", "observe_installation", "save_target"]
