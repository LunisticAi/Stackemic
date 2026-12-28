"""The environment file of one application that each normal start of its runtime reads.

Only the path is stored. The values stay in the file of the user.
"""

from __future__ import annotations

import json
from pathlib import Path

import platformdirs

from stackemic.security.files import read_private_file, write_private_text

from . import paths
from .paths import RUNTIME_PROFILE_ENVIRONMENT_KEY
from .supervision import SupervisorError, read_environment_file

_CODE = "application_runtime_environment_file_invalid"


def environment_root() -> Path:
    return Path(platformdirs.user_data_dir("stackemic", appauthor=False)) / "runtime-environments"


def _record(home: Path) -> Path:
    return environment_root() / f"{home.name}.json"


def store_environment_file(home: Path, path: Path) -> None:
    """Check ``path``, then remember it for the runtime at ``home``."""
    read_environment_file(path)
    record = _record(home)
    record.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    write_private_text(record, json.dumps({"environment_file": str(path)}))


def stored_environment_file(home: Path) -> Path | None:
    record = _record(home)
    if not record.exists():
        return None
    raw = read_private_file(record, max_bytes=64 * 1024, subject="stored environment file path")
    return Path(json.loads(raw)["environment_file"])


def forget_environment_file(home: Path) -> bool:
    try:
        _record(home).unlink()
    except FileNotFoundError:
        return False
    return True


def stored_environment(app: str, home: Path) -> dict[str, str]:
    """The variables of the stored file; none without a stored path."""
    path = stored_environment_file(home)
    if path is None:
        return {}
    try:
        values = read_environment_file(path)
    except SupervisorError as exc:
        # Without a name, ``mcp setup`` selects the checkout of the current folder.
        name = "" if paths.development_runtime_profile(app) is not None else f" {app}"
        raise SupervisorError(
            _CODE,
            f"The environment file {path} of {app} cannot be read: {exc} Correct the file, or "
            f"run: stackemic mcp setup{name} --no-environment-file",
        ) from exc
    # The caller chose this runtime home, so the file cannot choose another profile.
    values.pop(RUNTIME_PROFILE_ENVIRONMENT_KEY, None)
    return values
