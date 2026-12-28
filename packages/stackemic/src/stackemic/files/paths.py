"""Rules for the relative paths of the application files API."""

from __future__ import annotations

from .errors import FilePathError

RESERVED_FIRST_SEGMENTS = frozenset({"_stackemic", "_tenants"})
MAX_PATH_CHARS = 1024
MAX_SEGMENT_BYTES = 255
_WINDOWS_RESERVED = frozenset(
    {
        "CON",
        "PRN",
        "AUX",
        "NUL",
        *(f"COM{i}" for i in range(1, 10)),
        *(f"LPT{i}" for i in range(1, 10)),
    }
)
_FORBIDDEN = frozenset('<>:"|?*\\')


def relative_parts(path: str, *, allow_empty: bool = False) -> tuple[str, ...]:
    """The segments of a relative file path, or FilePathError."""
    if not isinstance(path, str):
        raise FilePathError("file path must be a str")
    if path == "":
        if allow_empty:
            return ()
        raise FilePathError("file path must not be empty")
    if len(path) > MAX_PATH_CHARS:
        raise FilePathError(f"file path is longer than {MAX_PATH_CHARS} characters")
    if path.startswith("/"):
        raise FilePathError("file path must be relative")
    for char in path:
        if ord(char) < 32 or char in _FORBIDDEN:
            raise FilePathError(f"file path contains a forbidden character: {char!r}")
    parts = tuple(path.split("/"))
    for segment in parts:
        if segment in {"", ".", ".."}:
            raise FilePathError("file path contains an empty, '.', or '..' segment")
        if len(segment.encode("utf-8", "surrogatepass")) > MAX_SEGMENT_BYTES:
            raise FilePathError(f"file path segment is longer than {MAX_SEGMENT_BYTES} bytes")
        if segment.endswith((".", " ")):
            raise FilePathError("file path segment must not end with '.' or a space")
        if segment.split(".", 1)[0].upper() in _WINDOWS_RESERVED:
            raise FilePathError(f"file path segment is a reserved name: {segment!r}")
    if parts[0] in RESERVED_FIRST_SEGMENTS:
        raise FilePathError(f"file path starts with a reserved segment: {parts[0]!r}")
    return parts


def tenant_parts(tenant: str | None) -> tuple[str, ...]:
    """The folder segments of a tenant scope."""
    if tenant is None:
        return ()
    if ":" in tenant or len(relative_parts(tenant)) != 1:
        raise FilePathError("tenant must be a single file path segment")
    return ("_tenants", tenant)
