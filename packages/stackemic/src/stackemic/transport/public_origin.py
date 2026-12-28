"""The public address of an application, as remote clients see it."""

from __future__ import annotations

from typing import Any
from urllib.parse import urlsplit

LOOPBACK_HOSTS = frozenset({"localhost", "127.0.0.1", "::1"})
_DEFAULT_PORTS = {"http": 80, "https": 443}


def normalize_public_origin(value: Any) -> str | None:
    """Return ``scheme://host[:port]``, or raise when ``value`` is not one public origin."""

    if value is None:
        return None
    error = ValueError(
        f"public_origin={value!r} is not an origin. Use https://host[:port] with no path, "
        "query, fragment or user part. http is accepted for loopback hosts only."
    )
    if not isinstance(value, str) or "?" in value or "#" in value:
        raise error
    try:
        parts = urlsplit(value)
        port = parts.port
    except ValueError:
        raise error from None
    scheme, host = parts.scheme, parts.hostname
    if (
        scheme not in _DEFAULT_PORTS
        or not host
        or "*" in host
        or parts.path not in ("", "/")
        or parts.username is not None
        or parts.password is not None
        or (scheme == "http" and host not in LOOPBACK_HOSTS)
    ):
        raise error
    netloc = f"[{host}]" if ":" in host else host
    if port is not None and port != _DEFAULT_PORTS[scheme]:
        netloc = f"{netloc}:{port}"
    return f"{scheme}://{netloc}"


def normalize_allowed_hosts(value: Any) -> tuple[str, ...]:
    """Return the lower-case host patterns of ``allowed_hosts``."""

    if value is None:
        return ()
    if isinstance(value, (str, bytes)):
        raise ValueError("allowed_hosts must be a sequence of host names, not one string.")
    hosts = []
    for entry in value:
        if not isinstance(entry, str) or not entry.strip() or "/" in entry:
            raise ValueError(
                f"allowed_hosts entry {entry!r} is not a host name. Use api.example.com or "
                "*.example.com, without a scheme or a path."
            )
        hosts.append(entry.strip().lower().strip("[]"))
    return tuple(hosts)


def root_public_origin(instance: Any) -> str | None:
    """The public origin of the root application that serves ``instance``."""

    while (parent := getattr(instance, "_preserving_parent", None)) is not None:
        instance = parent[0]
    return getattr(instance, "public_origin", None)


def public_base_url(instance: Any) -> str | None:
    """The public URL under which ``instance`` is served, or ``None`` without a public origin."""

    mounts: list[str] = []
    while (parent := getattr(instance, "_preserving_parent", None)) is not None:
        instance, mount_path = parent
        mounts.append(mount_path)
    origin = getattr(instance, "public_origin", None)
    return None if origin is None else origin + "".join(reversed(mounts))


__all__ = [
    "LOOPBACK_HOSTS",
    "normalize_allowed_hosts",
    "normalize_public_origin",
    "public_base_url",
    "root_public_origin",
]
