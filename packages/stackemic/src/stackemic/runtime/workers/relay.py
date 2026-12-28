"""What a worker does in the main process.

A commit, a live message and a job wake belong to the main process, which owns
the live subscribers, the change hooks, the job runtime and the node network.
"""

from __future__ import annotations

import asyncio
import contextlib
import inspect
from collections.abc import Callable
from functools import partial
from typing import TYPE_CHECKING, Any

from stackemic.mesh.resources import CapacityRefusal, JobDemand
from stackemic.runtime.serve.context_services.audit import AuditAPI

from .line import LineClosed, WorkerLine

if TYPE_CHECKING:
    from stackemic.runtime.network.capacity import CapacityGrant


class MainRelay:
    """Run the operations of one worker line on the main application.

    ``handle`` runs on the reader thread, so a notified operation ends before the
    main process reads the next frame, such as the result of the call.
    """

    def __init__(self, application: Any, loop: asyncio.AbstractEventLoop, line: WorkerLine) -> None:
        self._application = application
        self._loop = loop
        self._line = line
        # Embeddings that a cancel of the worker can stop, by token.
        self._embeddings: dict[int, Any] = {}
        # The capacity that the worker reserves now, by key.
        self._work: set[tuple[str, ...]] = set()
        self._operations: dict[str, Callable[..., Any]] = {
            "changes.committed": self._changes,
            "live.publish": self._publish,
            "jobs.wake": self._wake_jobs,
            "network.queued": self._queued,
            "network.work_started": self._work_started,
            "network.work_taken": self._work_taken,
            "network.work_loaded": self._work_loaded,
            "network.work_ended": self._work_ended,
            "object.call": self._object_call,
            "state.get": self._state,
            "embeddings.call": self._embeddings_call,
            "embeddings.cancel": self._embeddings_cancel,
            "events.emit_added": self._emit_added,
            "audit.append": AuditAPI._entries.append,
            "audit.entries": lambda: list(AuditAPI._entries),
            "audit.clear": AuditAPI._entries.clear,
        }

    def close(self) -> None:
        """Free what the worker held. The line calls it on the reader thread when it closes."""

        for key in tuple(self._work):
            self._work_ended(key)

    def handles(self, kind: str, values: tuple[Any, ...]) -> bool:
        """Return whether a frame is for the application, not for the current call."""

        if kind == "request":
            return True
        return kind == "notify" and values[0] in self._operations

    def handle(self, kind: str, values: tuple[Any, ...]) -> None:
        if kind == "notify":
            operation, args = values
            self._operations[operation](*args)
            return
        request_id, operation, args = values
        try:
            result = self._operations[operation](*args)
        except Exception as exc:
            self._reply(request_id, error=exc)
            return
        if inspect.isawaitable(result):
            waiting = asyncio.run_coroutine_threadsafe(_await(result), self._loop)
            if operation == "embeddings.call":
                token = args[0]
                self._embeddings[token] = waiting
                waiting.add_done_callback(lambda _done: self._embeddings.pop(token, None))
            waiting.add_done_callback(lambda done: self._finish(request_id, done))
            return
        self._reply(request_id, result)

    def _finish(self, request_id: int, done: Any) -> None:
        if done.cancelled():  # the worker stopped waiting
            return
        error = done.exception()
        if error is None:
            self._reply(request_id, done.result())
        else:
            self._reply(request_id, error=error)

    def _reply(self, request_id: int, value: Any = None, *, error: Any = None) -> None:
        with contextlib.suppress(LineClosed):
            self._line.reply(request_id, value, error=error)

    def _changes(self, changes: list[Any]) -> None:
        self._application._change_dispatcher.dispatch(changes)

    def _publish(self, topic: str, key: str | None, data: Any) -> None:
        self._application.live.publish(topic, key=key, data=data)

    def _wake_jobs(self) -> None:
        self._application.jobs.wake_for_worker()

    def _queued(self, new_work: bool) -> None:
        self._application.network.queued_changed(new_work=new_work)

    def _work_started(self, key: tuple[str, ...], demand: JobDemand) -> None:
        self._work.add(key)
        self._application.network.work_started(key, demand)

    def _work_taken(
        self, key: tuple[str, ...], demand: JobDemand, card_id: str | None
    ) -> CapacityGrant | CapacityRefusal:
        answer: CapacityGrant | CapacityRefusal
        answer = self._application.network.take_work(key, demand, card_id)
        if answer:
            self._work.add(key)
        return answer

    def _work_loaded(
        self, key: tuple[str, ...], memory_bytes: int | None, gpu_memory_bytes: int | None
    ) -> None:
        self._application.network.work_loaded(key, memory_bytes, gpu_memory_bytes)

    def _work_ended(self, key: tuple[str, ...]) -> None:
        self._work.discard(key)
        self._application.network.work_ended(key)

    def _embeddings_call(
        self, _token: int, application_id: str, operation: str, args: tuple[Any, ...]
    ) -> Any:
        runtime = dict(_applications(self._application))[application_id].embedding_runtime
        if operation == "embed":
            name, texts, role = args
            return runtime.embed(name, texts, role=role)
        return getattr(runtime, operation)(*args)

    def _embeddings_cancel(self, token: int) -> None:
        waiting = self._embeddings.get(token)
        if waiting is not None:
            waiting.cancel()

    def _state(self, application_id: str, index: int) -> Any:
        state = _states(dict(_applications(self._application))[application_id])[index].get()
        self._line.codec.pin(state)
        return state

    def _emit_added(self, name: str, payload: Any) -> Any:
        return self._application.events.bus.emit_added(name, payload)

    def _object_call(
        self, object_id: int, method: str, args: tuple[Any, ...], kwargs: dict[str, Any]
    ) -> Any:
        return getattr(self._line.codec.local_object(object_id), method)(*args, **kwargs)


def _applications(application: Any) -> list[tuple[str, Any]]:
    """Name each application that has its own runtimes, by application ID."""

    merged = getattr(application, "merged_applications", ()) or ()
    return [("root", application), *((str(child.name), child) for child in merged)]


def _states(application: Any) -> tuple[Any, ...]:
    manager = getattr(application, "_plugin_manager", None)
    return () if manager is None else manager.main_process_states()


def call_contexts(application: Any) -> dict[str, Any]:
    """The context values that a call takes to its worker, by name."""

    contexts: dict[str, Any] = {}
    for _application_id, owner in _applications(application):
        manager = getattr(owner, "_plugin_manager", None)
        if manager is not None:
            contexts.update({item.name: item for item in manager.call_contexts()})
    return contexts


def adopt_main_states(application: Any, line: WorkerLine) -> None:
    """Replace each main-process object of a worker with a proxy of the main one.

    The line must read, because every proxy comes back as a reply.
    """

    for application_id, owner in _applications(application):
        for index, state in enumerate(_states(owner)):
            state.replace(line.request("state.get", application_id, index).result())


async def _await(awaitable: Any) -> Any:
    return await awaitable


def _embedding_call(line: WorkerLine, application_id: str) -> Callable[..., Any]:
    def call(token: int, operation: str, args: tuple[Any, ...]) -> Any:
        return line.request("embeddings.call", token, application_id, operation, args)

    return call


def install_worker_relay(application: Any, line: WorkerLine) -> None:
    """Send what a worker application does to the main process."""

    def send(operation: str, *args: Any) -> None:
        # A closed line ends the worker: a committed write must not become an error.
        with contextlib.suppress(LineClosed):
            line.notify(operation, *args)

    dispatcher = getattr(application, "_change_dispatcher", None)
    if dispatcher is not None:
        dispatcher.forward_to(send)
    live = getattr(application, "live", None)
    if live is not None:
        live.forward_to(send)
    jobs = getattr(application, "jobs", None)
    if jobs is not None:
        from stackemic.runtime.serve.execution.services import endpoint_service_is_lazy

        jobs.relay_to(send, lazy=endpoint_service_is_lazy(application, "jobs", application_id=None))
    network = getattr(application, "network", None)
    if network is not None:
        network.relay_to(send, line.request)
    events = getattr(application, "events", None)
    if events is not None:
        events.bus.forward_to(partial(line.request, "events.emit_added"))
    AuditAPI.relay_to(send, line.request)
    for application_id, owner in _applications(application):
        runtime = getattr(owner, "embedding_runtime", None)
        if runtime is not None:
            runtime.delegate_to(
                _embedding_call(line, application_id), partial(send, "embeddings.cancel")
            )


__all__ = ["MainRelay", "adopt_main_states", "call_contexts", "install_worker_relay"]
