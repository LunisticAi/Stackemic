"""Bounded workspace scheduling for application CLI invocations."""

from __future__ import annotations

import asyncio
import os
import re
import time
import uuid
from collections import OrderedDict, deque
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Generic, TypeVar

_Result = TypeVar("_Result")
_TERMINAL_DIAGNOSTIC_LIMIT = 64
_DEFAULT_MAX_QUEUED_PER_WORKSPACE = 8
_DEFAULT_MAX_ACTIVE = 64
_DEFAULT_MAX_RUNNING = 8
_ACTIVE_STATES = frozenset({"queued", "running", "canceling"})
_TERMINAL_STATES = frozenset({"completed", "canceled", "expired"})


class CliSchedulerOverloaded(RuntimeError):
    """Raised before admission when bounded CLI capacity is exhausted."""

    def __init__(self, *, reason: str, queue_depth: int) -> None:
        super().__init__("Application runtime CLI scheduler is at capacity.")
        self.reason = reason
        self.queue_depth = queue_depth
        self.retry_after_seconds = 1


class CliQueueTimeout(RuntimeError):
    """Raised when queued work does not start before its client queue timeout."""

    def __init__(self, *, queue_timeout_seconds: float, diagnostic: dict[str, Any]) -> None:
        super().__init__(
            "Application runtime CLI invocation did not start within its "
            f"{queue_timeout_seconds:g} s queue timeout."
        )
        self.queue_timeout_seconds = queue_timeout_seconds
        self.diagnostic = diagnostic


@dataclass
class _Invocation:
    invocation_id: str
    workspace: Path
    invocation: Callable[[], Awaitable[Any]]
    future: asyncio.Future[Any]
    category: str
    queued_at: float
    coalescing_key: str | None = None
    coalescing_generation: int | None = None
    state: str = "queued"
    clients: int = 1
    started_at: float | None = None
    canceling_at: float | None = None
    completed_at: float | None = None
    cancellation_outcome: str | None = None
    queue_timeout_seconds: float | None = None
    queue_expiry: asyncio.TimerHandle | None = None
    execution: asyncio.Task[Any] | None = None


@dataclass
class _WorkspaceState:
    queue: deque[_Invocation] = field(default_factory=deque)
    running: _Invocation | None = None
    runner: asyncio.Task[None] | None = None
    mutation_generation: int = 0


class CliInvocationHandle(Generic[_Result]):
    """One client attachment to an admitted invocation."""

    def __init__(self, scheduler: WorkspaceCliScheduler, entry: _Invocation) -> None:
        self._scheduler = scheduler
        self._entry = entry
        self._released = False

    @property
    def invocation_id(self) -> str:
        return self._entry.invocation_id

    @property
    def queued(self) -> bool:
        return self._entry.state == "queued"

    async def result(self) -> _Result:
        disconnected = False
        try:
            return await asyncio.shield(self._entry.future)
        except asyncio.CancelledError:
            disconnected = True
            raise
        finally:
            await self._release(disconnected=disconnected)

    async def disconnect(self) -> None:
        await self._release(disconnected=True)

    async def _release(self, *, disconnected: bool) -> None:
        if self._released:
            return
        self._released = True
        await self._scheduler._release_client(self._entry, disconnected=disconnected)


class WorkspaceCliScheduler:
    """Bound admission and serialize CLI commands by canonical workspace.

    Invocations are coroutine factories. Canceling a running invocation
    cancels its task, and the workspace stays reserved until that task
    finishes, so the executor must stop the command before it re-raises.
    """

    def __init__(
        self,
        *,
        max_queued_per_workspace: int = _DEFAULT_MAX_QUEUED_PER_WORKSPACE,
        max_active: int = _DEFAULT_MAX_ACTIVE,
        max_running: int = _DEFAULT_MAX_RUNNING,
    ) -> None:
        self.max_queued_per_workspace = self._positive_limit(
            "max_queued_per_workspace", max_queued_per_workspace
        )
        self.max_active = self._positive_limit("max_active", max_active)
        self.max_running = self._positive_limit("max_running", max_running)
        if self.max_running > self.max_active:
            raise ValueError("max_running must not exceed max_active.")
        self._workspaces: dict[Path, _WorkspaceState] = {}
        self._entries: dict[str, _Invocation] = {}
        self._coalesced: dict[tuple[Path, str, int], _Invocation] = {}
        self._terminal: OrderedDict[str, dict[str, Any]] = OrderedDict()
        self._state_lock = asyncio.Lock()
        self._running_slots = asyncio.Semaphore(self.max_running)
        self._expiries: set[asyncio.Task[None]] = set()
        self._active_entries = 0
        self._active_clients = 0
        self._canceled_before_start_total = 0
        self._canceled_while_running_total = 0
        self._queue_timeout_total = 0
        self._overload_total = 0
        self._closed = False

    @classmethod
    def from_environment(cls) -> WorkspaceCliScheduler:
        max_active = cls._environment_limit(
            "STACKEMIC_RUNTIME_CLI_MAX_ACTIVE",
            _DEFAULT_MAX_ACTIVE,
        )
        return cls(
            max_queued_per_workspace=cls._environment_limit(
                "STACKEMIC_RUNTIME_CLI_MAX_QUEUED_PER_WORKSPACE",
                _DEFAULT_MAX_QUEUED_PER_WORKSPACE,
            ),
            max_active=max_active,
            max_running=cls._environment_limit(
                "STACKEMIC_RUNTIME_CLI_MAX_RUNNING",
                min(_DEFAULT_MAX_RUNNING, os.cpu_count() or 1, max_active),
            ),
        )

    async def submit(
        self,
        workspace: Path,
        invocation: Callable[[], Awaitable[_Result]],
        *,
        command_category: str = "cli",
        read_only: bool = False,
        coalescing_key: str | None = None,
        queue_timeout_seconds: float | None = None,
    ) -> CliInvocationHandle[_Result]:
        canonical_workspace = workspace.resolve()
        safe_category = self._safe_category(command_category)
        if queue_timeout_seconds is not None and not queue_timeout_seconds > 0:
            raise ValueError("queue_timeout_seconds must be positive.")
        async with self._state_lock:
            if self._closed:
                raise RuntimeError("Application runtime CLI scheduler is closed.")
            state = self._workspaces.get(canonical_workspace)
            if read_only and coalescing_key:
                existing = self._coalesced.get(
                    (
                        canonical_workspace,
                        coalescing_key,
                        0 if state is None else state.mutation_generation,
                    )
                )
                if existing is not None and existing.state in {"queued", "running"}:
                    if self._active_clients >= self.max_active:
                        self._raise_overloaded("global_active_full", self._active_clients)
                    existing.clients += 1
                    self._active_clients += 1
                    if existing.state == "queued":
                        self._extend_queue_timeout(existing, queue_timeout_seconds)
                    return CliInvocationHandle(self, existing)

            if self._active_entries >= self.max_active or self._active_clients >= self.max_active:
                self._raise_overloaded(
                    "global_active_full",
                    max(self._active_entries, self._active_clients),
                )
            state = self._workspaces.setdefault(canonical_workspace, _WorkspaceState())
            if len(state.queue) >= self.max_queued_per_workspace:
                self._raise_overloaded("workspace_queue_full", len(state.queue))
            if not read_only:
                state.mutation_generation += 1

            future = asyncio.get_running_loop().create_future()
            future.add_done_callback(self._consume_future_exception)
            entry = _Invocation(
                invocation_id=uuid.uuid4().hex,
                workspace=canonical_workspace,
                invocation=invocation,
                future=future,
                category=safe_category,
                queued_at=time.monotonic(),
                coalescing_key=coalescing_key if read_only and coalescing_key else None,
                coalescing_generation=(
                    state.mutation_generation if read_only and coalescing_key else None
                ),
            )
            state.queue.append(entry)
            self._extend_queue_timeout(entry, queue_timeout_seconds)
            self._entries[entry.invocation_id] = entry
            self._active_entries += 1
            self._active_clients += 1
            if entry.coalescing_key is not None and entry.coalescing_generation is not None:
                self._coalesced[
                    (
                        canonical_workspace,
                        entry.coalescing_key,
                        entry.coalescing_generation,
                    )
                ] = entry
            if state.runner is None:
                state.runner = asyncio.create_task(
                    self._run_workspace(canonical_workspace, state),
                    name="stackemic-cli-workspace",
                )
                state.runner.add_done_callback(self._consume_task_exception)
            return CliInvocationHandle(self, entry)

    def snapshot(self) -> dict[str, Any]:
        now = time.monotonic()
        active_entries = [
            entry for entry in self._entries.values() if entry.state in _ACTIVE_STATES
        ]
        queued = [entry for entry in active_entries if entry.state == "queued"]
        canceling = [entry for entry in active_entries if entry.state == "canceling"]
        running = [entry for entry in active_entries if entry.state in {"running", "canceling"}]
        workspaces = {entry.workspace for entry in active_entries}
        return {
            "active": len(active_entries),
            "capacity": {
                "global_active": self.max_active,
                "global_running": self.max_running,
                "workspace_queued": self.max_queued_per_workspace,
            },
            "canceled_before_start_total": self._canceled_before_start_total,
            "canceled_while_running_total": self._canceled_while_running_total,
            "canceling": len(canceling),
            "clients": self._active_clients,
            "oldest_canceling_age_seconds": self._oldest_age(
                now, (entry.canceling_at for entry in canceling)
            ),
            "oldest_queued_age_seconds": self._oldest_age(
                now, (entry.queued_at for entry in queued)
            ),
            "overload_total": self._overload_total,
            "queue_timeout_total": self._queue_timeout_total,
            "queued": len(queued),
            "running": len(running),
            "workspaces": len(workspaces),
        }

    def diagnostic(self, invocation_id: str) -> dict[str, Any] | None:
        entry = self._entries.get(invocation_id)
        if entry is None:
            terminal = self._terminal.get(invocation_id)
            return None if terminal is None else dict(terminal)
        if entry.state in _TERMINAL_STATES:
            return dict(self._terminal[entry.invocation_id])
        return self._diagnostic_record(
            entry,
            now=time.monotonic(),
            queue_position=self._queue_position(entry),
        )

    def shutdown(self) -> None:
        self._closed = True

    async def _run_workspace(self, workspace: Path, state: _WorkspaceState) -> None:
        while True:
            async with self._state_lock:
                while state.queue and state.queue[0].state != "queued":
                    state.queue.popleft()
                if not state.queue:
                    state.runner = None
                    if state.running is None and self._workspaces.get(workspace) is state:
                        self._workspaces.pop(workspace)
                    return
                entry = state.queue[0]

            acquired = False
            try:
                await self._running_slots.acquire()
                acquired = True
                async with self._state_lock:
                    if entry.state != "queued" or not state.queue or state.queue[0] is not entry:
                        continue
                    state.queue.popleft()
                    state.running = entry
                    entry.state = "running"
                    entry.started_at = time.monotonic()
                    self._cancel_queue_timeout(entry)
                    execution = asyncio.create_task(
                        self._execute(entry.invocation),
                        name="stackemic-cli-invocation",
                    )
                    entry.execution = execution

                # Waiting does not cancel execution; only client release does.
                await asyncio.wait((execution,))
                async with self._state_lock:
                    canceled = execution.cancelled()
                    self._complete_entry(entry, state, canceled=canceled)
                if not entry.future.done():
                    if canceled:
                        entry.future.cancel()
                    elif (error := execution.exception()) is not None:
                        entry.future.set_exception(error)
                    else:
                        entry.future.set_result(execution.result())
            finally:
                if acquired:
                    self._running_slots.release()

    async def _release_client(self, entry: _Invocation, *, disconnected: bool) -> None:
        runner_to_cancel: asyncio.Task[None] | None = None
        async with self._state_lock:
            if entry.clients <= 0:
                return
            entry.clients -= 1
            self._active_clients -= 1
            if entry.clients > 0:
                return
            if entry.state == "queued" and disconnected:
                state = self._workspaces.get(entry.workspace)
                if state is not None:
                    try:
                        state.queue.remove(entry)
                    except ValueError:
                        pass
                entry.cancellation_outcome = "canceled_before_start"
                self._canceled_before_start_total += 1
                self._terminalize(entry, "canceled")
                if not entry.future.done():
                    entry.future.cancel()
                if state is not None and not state.queue and state.running is None:
                    runner_to_cancel = state.runner
                    state.runner = None
                    self._workspaces.pop(entry.workspace, None)
            elif entry.state == "running" and disconnected:
                entry.state = "canceling"
                entry.canceling_at = time.monotonic()
                entry.cancellation_outcome = "client_disconnected"
                if entry.execution is not None:
                    entry.execution.cancel()
            elif entry.state in _TERMINAL_STATES:
                self._terminal[entry.invocation_id] = self._diagnostic_record(
                    entry,
                    now=time.monotonic(),
                    queue_position=None,
                )
                self._entries.pop(entry.invocation_id, None)
        if runner_to_cancel is not None:
            runner_to_cancel.cancel()

    def _complete_entry(
        self,
        entry: _Invocation,
        state: _WorkspaceState,
        *,
        canceled: bool,
    ) -> None:
        state.running = None
        if canceled:
            self._canceled_while_running_total += 1
        self._terminalize(entry, "canceled" if canceled else "completed")

    @staticmethod
    async def _execute(invocation: Callable[[], Awaitable[Any]]) -> Any:
        return await invocation()

    def _extend_queue_timeout(self, entry: _Invocation, timeout_seconds: float | None) -> None:
        if timeout_seconds is None:
            return
        deadline = time.monotonic() + timeout_seconds
        current = entry.queue_expiry
        if current is not None and current.when() >= deadline:
            return
        self._cancel_queue_timeout(entry)
        entry.queue_timeout_seconds = timeout_seconds
        entry.queue_expiry = asyncio.get_running_loop().call_later(
            timeout_seconds,
            self._start_expiry,
            entry,
        )

    @staticmethod
    def _cancel_queue_timeout(entry: _Invocation) -> None:
        if entry.queue_expiry is not None:
            entry.queue_expiry.cancel()
            entry.queue_expiry = None

    def _start_expiry(self, entry: _Invocation) -> None:
        task = asyncio.create_task(self._expire(entry), name="stackemic-cli-queue-timeout")
        self._expiries.add(task)
        task.add_done_callback(self._expiries.discard)

    async def _expire(self, entry: _Invocation) -> None:
        runner_to_cancel: asyncio.Task[None] | None = None
        async with self._state_lock:
            if entry.state != "queued":
                return
            entry.queue_expiry = None
            queue_position = self._queue_position(entry)
            state = self._workspaces.get(entry.workspace)
            if state is not None:
                state.queue.remove(entry)
            entry.cancellation_outcome = "queue_timeout"
            self._queue_timeout_total += 1
            self._terminalize(entry, "expired", queue_position=queue_position)
            if not entry.future.done():
                entry.future.set_exception(
                    CliQueueTimeout(
                        queue_timeout_seconds=entry.queue_timeout_seconds or 0.0,
                        diagnostic=dict(self._terminal[entry.invocation_id]),
                    )
                )
            if state is not None and not state.queue and state.running is None:
                runner_to_cancel = state.runner
                state.runner = None
                self._workspaces.pop(entry.workspace, None)
        if runner_to_cancel is not None:
            runner_to_cancel.cancel()

    def _queue_position(self, entry: _Invocation) -> int | None:
        state = self._workspaces.get(entry.workspace)
        if entry.state != "queued" or state is None:
            return None
        return next(
            (index for index, queued in enumerate(state.queue, start=1) if queued is entry),
            None,
        )

    def _terminalize(
        self,
        entry: _Invocation,
        terminal_state: str,
        *,
        queue_position: int | None = None,
    ) -> None:
        self._cancel_queue_timeout(entry)
        entry.state = terminal_state
        entry.completed_at = time.monotonic()
        self._active_entries -= 1
        if entry.coalescing_key is not None and entry.coalescing_generation is not None:
            self._coalesced.pop(
                (entry.workspace, entry.coalescing_key, entry.coalescing_generation),
                None,
            )
        record = self._diagnostic_record(
            entry,
            now=entry.completed_at,
            queue_position=queue_position,
        )
        self._terminal[entry.invocation_id] = record
        self._terminal.move_to_end(entry.invocation_id)
        while len(self._terminal) > _TERMINAL_DIAGNOSTIC_LIMIT:
            self._terminal.popitem(last=False)
        if entry.clients == 0:
            self._entries.pop(entry.invocation_id, None)

    def _diagnostic_record(
        self,
        entry: _Invocation,
        *,
        now: float,
        queue_position: int | None,
    ) -> dict[str, Any]:
        execution_started = entry.started_at
        completed = entry.completed_at
        return {
            "cancellation_outcome": entry.cancellation_outcome,
            "category": entry.category,
            "clients": entry.clients,
            "completed": entry.completed_at is not None,
            "execution_duration_seconds": (
                0.0
                if execution_started is None
                else round((completed or now) - execution_started, 6)
            ),
            "invocation_id": entry.invocation_id,
            "queue_position": queue_position,
            "queue_wait_seconds": round(
                (execution_started or completed or now) - entry.queued_at, 6
            ),
            "state": entry.state,
        }

    def _raise_overloaded(self, reason: str, queue_depth: int) -> None:
        self._overload_total += 1
        raise CliSchedulerOverloaded(reason=reason, queue_depth=queue_depth)

    @staticmethod
    def _positive_limit(name: str, value: int) -> int:
        if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
            raise ValueError(f"{name} must be a positive integer.")
        return value

    @classmethod
    def _environment_limit(cls, name: str, default: int) -> int:
        raw = os.getenv(name, str(default))
        try:
            value = int(raw)
        except ValueError as exc:
            raise ValueError(f"{name} must be a positive integer.") from exc
        return cls._positive_limit(name, value)

    @staticmethod
    def _safe_category(value: str) -> str:
        normalized = str(value).strip().lower()
        if len(normalized) > 32 or re.fullmatch(r"[a-z0-9][a-z0-9_-]*", normalized) is None:
            return "cli"
        return normalized

    @staticmethod
    def _oldest_age(now: float, timestamps: Any) -> float:
        present = [timestamp for timestamp in timestamps if timestamp is not None]
        return 0.0 if not present else round(now - min(present), 6)

    @staticmethod
    def _consume_future_exception(future: asyncio.Future[Any]) -> None:
        if not future.cancelled():
            future.exception()

    @staticmethod
    def _consume_task_exception(task: asyncio.Task[Any]) -> None:
        if not task.cancelled():
            task.exception()


__all__ = [
    "CliInvocationHandle",
    "CliQueueTimeout",
    "CliSchedulerOverloaded",
    "WorkspaceCliScheduler",
]
