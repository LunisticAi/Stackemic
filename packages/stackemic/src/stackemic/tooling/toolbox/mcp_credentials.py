"""The private credential files of the MCP servers of an application.

The files live in the user data folder, not below the runtime home: the runtime home is in the
cache folder, which a user can clear.
"""

from __future__ import annotations

import base64
import json
import os
import re
import shutil
from collections.abc import Mapping
from datetime import UTC, datetime
from pathlib import Path

import platformdirs

from stackemic.adapters.sdk.application_context import load_application_invocation_context
from stackemic.security.files import write_private_text
from stackemic.security.redaction import credential_values_from_headers

# The characters of an application or server name; a name that starts with a dot could leave
# the folder.
_NAME = re.compile(r"(?!\.)[A-Za-z0-9._-]+")


def credential_root() -> Path:
    return Path(platformdirs.user_data_dir("stackemic", appauthor=False)) / "mcp-credentials"


def _checked(name: str) -> str:
    if _NAME.fullmatch(name) is None:
        raise ValueError(f"'{name}' is not a name that a credential file can use.")
    return name


def credential_file(owner: str, runtime: str, server: str) -> Path:
    return credential_root() / _checked(owner) / _checked(runtime) / f"{_checked(server)}.json"


def _headers(path: Path) -> Mapping[str, str] | None:
    """The headers of a private credential file, or ``None`` when it cannot be used."""
    try:
        context = load_application_invocation_context(
            provenance="installed-mcp",
            environ={"STACKEMIC_APPLICATION_CONTEXT_FILE": str(path)},
        )
    except (RuntimeError, ValueError, OSError):
        return None
    return context.headers if credential_values_from_headers(context.headers) else None


def _expiry(headers: Mapping[str, str]) -> datetime | None:
    """The ``exp`` value of a bearer token in the JWT format. The signature is not checked:
    the value is only shown."""
    for value in headers.values():
        scheme, _, token = value.partition(" ")
        parts = token.split(".")
        if scheme.lower() != "bearer" or len(parts) != 3:
            continue
        try:
            body = parts[1] + "=" * (-len(parts[1]) % 4)
            claims = json.loads(base64.urlsafe_b64decode(body))
            return datetime.fromtimestamp(float(claims["exp"]), UTC)
        except (ValueError, TypeError, KeyError, OverflowError, OSError):
            continue
    return None


def is_ready(path: Path) -> bool:
    """True when the file is private, holds a credential, and the credential has not expired."""
    headers = _headers(path)
    if headers is None:
        return False
    expires = _expiry(headers)
    return expires is None or expires > datetime.now(UTC)


def expires_at(path: Path) -> datetime | None:
    headers = _headers(path)
    return None if headers is None else _expiry(headers)


def write_credential(path: Path, headers: Mapping[str, str]) -> None:
    root = credential_root()
    folder = root
    for part in ("", *path.parent.relative_to(root).parts):
        folder = folder / part
        folder.mkdir(mode=0o700, parents=True, exist_ok=True)
        if os.name != "nt":
            folder.chmod(0o700)
    write_private_text(path, json.dumps({"headers": dict(headers)}))


def remove_credentials(owner: str) -> bool:
    """Delete the credentials of ``owner``; ``False`` when it has none."""
    folder = credential_root() / _checked(owner)
    if not folder.is_dir():
        return False
    shutil.rmtree(folder)
    return True
