"""Threads that start in an empty context.

A free-threaded interpreter copies the context of the caller into a new thread. A Stackemic
thread must not see the request, session, or async library of the code that starts it.

This module imports the standard library only: the launcher loads it.
"""

from __future__ import annotations

import threading
from collections.abc import Callable
from contextvars import Context
from typing import Any


def isolated_thread(
    target: Callable[..., Any], *args: Any, name: str, daemon: bool = True
) -> threading.Thread:
    """Return an unstarted thread that runs target(*args) in an empty context."""
    return threading.Thread(target=Context().run, args=(target, *args), name=name, daemon=daemon)
