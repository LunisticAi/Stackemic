"""The environment of the caller of one installed CLI command.

The launcher sends its own environment with each CLI request. The CLI worker
that runs the command applies it to ``os.environ`` for that one command, then
restores the runtime environment. Variables whose names start with
``STACKEMIC_`` belong to the runtime: callers never send them, and commands see
the runtime values.
"""

from __future__ import annotations

import hashlib
import json
import os
from collections.abc import Iterator, Mapping
from contextlib import contextmanager

RUNTIME_ENVIRONMENT_PREFIX = "STACKEMIC_"
MAX_CALLER_ENVIRONMENT_BYTES = 1024 * 1024
_INVALID = "environment must be a JSON object of strings"


def _runtime_owned(name: str) -> bool:
    return name.upper().startswith(RUNTIME_ENVIRONMENT_PREFIX)


def caller_environment(environ: Mapping[str, str]) -> dict[str, str]:
    """Return the variables of ``environ`` that a CLI request carries."""

    return {name: value for name, value in environ.items() if not _runtime_owned(name)}


def parse_caller_environment(value: object) -> dict[str, str]:
    """Validate the ``environment`` member of a CLI request."""

    if not isinstance(value, Mapping):
        raise ValueError(_INVALID)
    environment: dict[str, str] = {}
    size = 0
    for name, item in value.items():
        if not isinstance(name, str) or not isinstance(item, str):
            raise ValueError(_INVALID)
        if not name or "=" in name or "\0" in name or "\0" in item:
            raise ValueError(f"environment variable {name!r} has an invalid name or value")
        if _runtime_owned(name):
            raise ValueError(f"environment must not contain the runtime variable {name!r}")
        size += len(name.encode("utf-8", "surrogatepass"))
        size += len(item.encode("utf-8", "surrogatepass")) + 2
        if size > MAX_CALLER_ENVIRONMENT_BYTES:
            raise ValueError("environment exceeds 1 MiB")
        environment[name] = item
    return environment


def caller_environment_digest(environment: Mapping[str, str]) -> str:
    """Return a stable digest that keys read-only CLI coalescing."""

    encoded = json.dumps(dict(sorted(environment.items())), separators=(",", ":"))
    return hashlib.sha256(encoded.encode("ascii")).hexdigest()


@contextmanager
def applied_caller_environment(environment: Mapping[str, str]) -> Iterator[None]:
    """Run one command with the caller environment, then restore the runtime one."""

    runtime = dict(os.environ)
    os.environ.clear()
    os.environ.update({name: value for name, value in runtime.items() if _runtime_owned(name)})
    os.environ.update(environment)
    try:
        yield
    finally:
        os.environ.clear()
        os.environ.update(runtime)


__all__ = [
    "MAX_CALLER_ENVIRONMENT_BYTES",
    "RUNTIME_ENVIRONMENT_PREFIX",
    "applied_caller_environment",
    "caller_environment",
    "caller_environment_digest",
    "parse_caller_environment",
]
