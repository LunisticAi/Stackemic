"""Hide the coding agents that are installed as applications on the test computer.

setmyvibe looks for an agent on ``PATH`` and then in fixed system folders, such as
``/Applications/Cursor.app``. A test controls ``PATH`` and the home folder, not these.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

APPLICATION_FOLDERS = ("/Applications", "/opt", "/snap", "/usr/share")
PROBE = "setmyvibe.integrations.processes.Processes.exists"


def exists_outside_application_folders(_probe: Any, path: Path) -> bool:
    return not any(path.is_relative_to(folder) for folder in APPLICATION_FOLDERS) and path.exists()


def hide_installed_applications() -> None:
    """For a child process, which no fixture can patch."""
    from setmyvibe.integrations.processes import Processes

    Processes.exists = exists_outside_application_folders  # type: ignore[method-assign]
