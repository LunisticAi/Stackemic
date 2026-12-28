"""Point-in-time task and thread stacks of one application runtime.

The dump names code locations only. It never includes local variables,
arguments, or source text, so it carries no request data or secrets.
"""

from __future__ import annotations

import asyncio
import os
import sys
import threading
import time
import traceback
from types import FrameType
from typing import Any

_MAX_FRAMES = 64


def runtime_stack_dump() -> dict[str, Any]:
    """Describe every asyncio task of the running loop and every thread."""

    return {
        "captured_at": time.time(),
        "pid": os.getpid(),
        "tasks": _task_stacks(),
        "threads": _thread_stacks(),
    }


def _task_stacks() -> list[dict[str, Any]]:
    try:
        tasks = asyncio.all_tasks()
    except RuntimeError:
        return []
    entries: list[dict[str, Any]] = []
    for task in sorted(tasks, key=lambda item: item.get_name()):
        coroutine = task.get_coro()
        frames, awaiting = _await_chain(coroutine)
        entries.append(
            {
                "name": task.get_name(),
                "coroutine": getattr(coroutine, "__qualname__", type(coroutine).__name__),
                "stack": [_location(frame) for frame in frames],
                "awaiting": awaiting,
            }
        )
    return entries


def _await_chain(coroutine: Any) -> tuple[list[FrameType], str | None]:
    """Follow ``cr_await`` from the task's coroutine to its innermost frame."""

    frames: list[FrameType] = []
    current = coroutine
    while current is not None and len(frames) < _MAX_FRAMES:
        frame = getattr(current, "cr_frame", None) or getattr(current, "gi_frame", None)
        if frame is None:
            break
        frames.append(frame)
        awaited = getattr(current, "cr_await", None)
        if awaited is None:
            awaited = getattr(current, "gi_yieldfrom", None)
        if awaited is None:
            return frames, None
        if not (hasattr(awaited, "cr_frame") or hasattr(awaited, "gi_frame")):
            return frames, type(awaited).__qualname__
        current = awaited
    return frames, None


def _thread_stacks() -> list[dict[str, Any]]:
    names = {thread.ident: thread for thread in threading.enumerate()}
    entries: list[dict[str, Any]] = []
    for ident, frame in sorted(sys._current_frames().items()):
        thread = names.get(ident)
        summary = traceback.StackSummary.extract(
            traceback.walk_stack(frame),
            limit=_MAX_FRAMES,
            lookup_lines=False,
        )
        entries.append(
            {
                "ident": ident,
                "name": thread.name if thread is not None else None,
                "daemon": thread.daemon if thread is not None else None,
                "stack": [
                    f"{item.filename}:{item.lineno} in {item.name}" for item in reversed(summary)
                ],
            }
        )
    return entries


def _location(frame: FrameType) -> str:
    code = frame.f_code
    name = getattr(code, "co_qualname", code.co_name)
    return f"{code.co_filename}:{frame.f_lineno} in {name}"


__all__ = ["runtime_stack_dump"]
