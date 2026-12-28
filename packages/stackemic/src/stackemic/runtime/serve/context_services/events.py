"""Instance-scoped event bus for Stackemic."""

from __future__ import annotations

import asyncio
import inspect
import logging
import re
from concurrent.futures import Future
from contextvars import ContextVar
from dataclasses import dataclass
from typing import (
    TYPE_CHECKING,
    Any,
    Callable,
    Coroutine,
    Dict,
    List,
    Optional,
    Tuple,
    TypeVar,
    cast,
)

from stackemic._threads import isolated_thread
from stackemic.core.errors import UnavailableInWorkerError

if TYPE_CHECKING:
    from stackemic.runtime.stackemic import Stackemic

logger = logging.getLogger("stackemic.runtime.serve.context_services.events")

_MISSING = object()
_T = TypeVar("_T")


def _run_coroutine_blocking(coroutine_factory: Callable[[], Coroutine[Any, Any, _T]]) -> _T:
    outcome: Dict[str, Any] = {}
    runner_cls = getattr(asyncio, "Runner", None)

    def runner() -> None:
        loop: Optional[asyncio.AbstractEventLoop] = None
        try:
            if runner_cls is not None:
                with runner_cls() as async_runner:
                    outcome["value"] = async_runner.run(coroutine_factory())
                    return

            loop = asyncio.new_event_loop()
            asyncio.set_event_loop(loop)
            loop_task: asyncio.Task[Any] = loop.create_task(coroutine_factory())
            outcome["value"] = loop.run_until_complete(loop_task)
        except BaseException as exc:
            outcome["error"] = exc
        finally:
            if loop is not None:
                try:
                    loop_task.cancel()
                except Exception:
                    pass

                try:
                    pending_tasks = asyncio.all_tasks(loop)
                except RuntimeError:
                    pending_tasks = set()

                if pending_tasks:
                    for task in pending_tasks:
                        task.cancel()

                    try:
                        loop.run_until_complete(
                            asyncio.gather(*pending_tasks, return_exceptions=True)
                        )
                    except Exception:
                        pass

                try:
                    loop.run_until_complete(loop.shutdown_asyncgens())
                except Exception:
                    pass

                try:
                    loop.run_until_complete(loop.shutdown_default_executor())
                except AttributeError:
                    pass
                except Exception:
                    pass

                try:
                    loop.close()
                finally:
                    asyncio.set_event_loop(None)

    thread = isolated_thread(runner, name="stackemic-event-bridge", daemon=False)
    thread.start()
    thread.join()
    if "error" in outcome:
        raise outcome["error"]
    return cast(_T, outcome.get("value"))


def _normalize_segment(value: str) -> str:
    raw = (value or "").strip()
    if not raw:
        return "unknown"
    snake = re.sub(r"([a-z0-9])([A-Z])", r"\1_\2", raw)
    snake = snake.replace("-", "_").replace("/", "_").replace(" ", "_")
    snake = re.sub(r"[^a-zA-Z0-9_]+", "_", snake)
    snake = re.sub(r"_+", "_", snake).strip("_")
    return snake.lower() or "unknown"


@dataclass(frozen=True)
class EventContext:
    """Request-scoped context used for inferred event names."""

    stack: str
    owner: str
    endpoint: str
    path: str
    http_method: str
    request_id: Optional[str] = None
    application_id: str = "root"
    project_key: str = ""
    activation_identities: tuple[dict[str, str], ...] = ()

    @property
    def inferred_name(self) -> str:
        return (
            f"{_normalize_segment(self.stack)}."
            f"{_normalize_segment(self.owner)}."
            f"{_normalize_segment(self.endpoint)}"
        )


class EventBus:
    """In-process event bus with priority-ordered handlers."""

    def __init__(self) -> None:
        self._handlers: Dict[str, List[Tuple[int, Callable[[Any], Any]]]] = {}
        # The handlers that every process of the application has, by identity.
        self._declared: Optional[Dict[int, Tuple[int, Callable[[Any], Any]]]] = None
        # In a worker: ask the main process to run its added handlers.
        self._forward: Optional[Callable[[str, Any], Future[List[Any]]]] = None
        self._main_added: frozenset[str] = frozenset()

    def seal(self) -> None:
        """Mark the current handlers as declared. Later calls change nothing."""

        if self._declared is None:
            self._declared = {id(e): e for entries in self._handlers.values() for e in entries}

    def added_names(self) -> Tuple[str, ...]:
        """Return the events with a handler that only this process has."""

        declared = self._declared
        if declared is None:
            return ()
        return tuple(
            name
            for name, entries in self._handlers.items()
            if any(id(entry) not in declared for entry in entries)
        )

    def forward_to(self, request: Callable[[str, Any], Future[List[Any]]]) -> None:
        self._forward = request

    def expect_added(self, names: Tuple[str, ...]) -> None:
        """In a worker, name the events that the main process has added handlers for."""

        self._main_added = frozenset(names)

    async def emit_added(self, event_name: str, payload: Any = None) -> List[Any]:
        """Run only the handlers added after ``seal``."""

        declared = self._declared or {}
        return [
            await self._run_handler(event_name, entry[1], payload)
            for entry in tuple(self._handlers.get(event_name, []))
            if id(entry) not in declared
        ]

    def on(
        self,
        event_name: str,
        *,
        priority: int = 0,
    ) -> Callable[[Callable[[Any], Any]], Callable[[Any], Any]]:
        """Decorator form of subscribe()."""

        def decorator(handler: Callable[[Any], Any]) -> Callable[[Any], Any]:
            self.subscribe(event_name, handler, priority=priority)
            return handler

        return decorator

    def subscribe(
        self,
        event_name: str,
        handler: Callable[[Any], Any],
        *,
        priority: int = 0,
    ) -> None:
        if not isinstance(event_name, str) or not event_name.strip():
            raise ValueError("event_name must be a non-empty string.")
        if self._forward is not None and get_event_context() is not None:
            raise UnavailableInWorkerError(
                "events.subscribe() during a call runs only in the main process. "
                "Subscribe in app.py, or remove the endpoint from workers.py."
            )
        normalized_name = event_name.strip()
        handler_list = self._handlers.setdefault(normalized_name, [])
        handler_list.append((int(priority), handler))
        handler_list.sort(key=lambda entry: -entry[0])

    def unsubscribe(self, event_name: str, handler: Callable[[Any], Any]) -> None:
        handler_list = self._handlers.get(event_name)
        if not handler_list:
            return
        filtered = [entry for entry in handler_list if entry[1] is not handler]
        if filtered:
            self._handlers[event_name] = filtered
            return
        self._handlers.pop(event_name, None)

    def listeners(self, event_name: str) -> List[Callable[[Any], Any]]:
        return [handler for _, handler in self._handlers.get(event_name, [])]

    def has_handlers(self, event_name: str) -> bool:
        return bool(self._handlers.get(event_name))

    async def _run_handler(
        self,
        event_name: str,
        handler: Callable[[Any], Any],
        payload: Any,
    ) -> Any:
        try:
            if inspect.iscoroutinefunction(handler):
                return await handler(payload)
            result = handler(payload)
            if inspect.isawaitable(result):
                return await result
            return result
        except Exception:
            logger.exception(
                "Event handler '%s' failed for '%s'",
                getattr(handler, "__name__", repr(handler)),
                event_name,
            )
            return None

    async def emit(
        self,
        event_name: str,
        payload: Any = None,
    ) -> List[Any]:
        results: List[Any] = []
        for _, handler in self._handlers.get(event_name, []):
            results.append(await self._run_handler(event_name, handler, payload))
        if self._forward is not None and event_name in self._main_added:
            added: List[Any] = await asyncio.wrap_future(self._forward(event_name, payload))
            results.extend(added)
        return results

    def emit_sync(self, event_name: str, payload: Any = None) -> List[Any]:
        try:
            asyncio.get_running_loop()
            raise RuntimeError(
                "emit_sync() cannot be used while an event loop is running; "
                "use await events.emit(...) instead."
            )
        except RuntimeError as exc:
            if "cannot be used while an event loop is running" in str(exc):
                raise

        return cast(List[Any], _run_coroutine_blocking(lambda: self.emit(event_name, payload)))


_current_events_api: ContextVar[Optional["EventsAPI"]] = ContextVar(
    "stackemic_current_events_api",
    default=None,
)
_current_event_context: ContextVar[Optional[EventContext]] = ContextVar(
    "stackemic_current_event_context",
    default=None,
)


class EventsAPI:
    """Instance-bound events façade exposed as `api.events` and injected `events`."""

    def __init__(
        self,
        app: Optional["Stackemic"] = None,
        *,
        bus: Optional[EventBus] = None,
    ) -> None:
        self._app = app
        self._bus = bus or EventBus()

    @property
    def app(self) -> Optional["Stackemic"]:
        return self._app

    @property
    def bus(self) -> EventBus:
        return self._bus

    @property
    def stack_name(self) -> str:
        if self._app is None:
            return "stack"
        return _normalize_segment(getattr(self._app, "name", "stack"))

    def current(self) -> "EventsAPI":
        return get_current_events_api()

    def on(
        self,
        event_name: str,
        *,
        priority: int = 0,
    ) -> Callable[[Callable[[Any], Any]], Callable[[Any], Any]]:
        return self._bus.on(event_name, priority=priority)

    def subscribe(
        self,
        event_name: str,
        handler: Callable[[Any], Any],
        *,
        priority: int = 0,
    ) -> None:
        self._bus.subscribe(event_name, handler, priority=priority)

    def unsubscribe(self, event_name: str, handler: Callable[[Any], Any]) -> None:
        self._bus.unsubscribe(event_name, handler)

    def listeners(self, event_name: str) -> List[Callable[[Any], Any]]:
        return self._bus.listeners(event_name)

    def has_handlers(self, event_name: str) -> bool:
        return self._bus.has_handlers(event_name)

    @staticmethod
    def _caller_is_coroutine() -> bool:
        frame = inspect.currentframe()
        try:
            caller = frame.f_back if frame is not None else None
            if caller is not None:
                caller = caller.f_back
            if caller is None:
                return False
            return bool(caller.f_code.co_flags & inspect.CO_COROUTINE)
        finally:
            del frame

    def _resolve_emit_call(
        self,
        event_or_payload: Any,
        payload: Any,
    ) -> Tuple[str, Any]:
        if payload is _MISSING:
            context = get_event_context()
            if context is None:
                raise RuntimeError(
                    "Cannot infer event name outside an endpoint context. "
                    "Use events.emit('event.name', payload)."
                )
            return context.inferred_name, event_or_payload

        if not isinstance(event_or_payload, str) or not event_or_payload.strip():
            raise ValueError(
                "Explicit emission requires first argument to be a non-empty event name string."
            )
        return event_or_payload.strip(), payload

    async def emit_async(
        self,
        event_or_payload: Any = None,
        payload: Any = _MISSING,
    ) -> List[Any]:
        event_name, event_payload = self._resolve_emit_call(event_or_payload, payload)
        return await self._bus.emit(event_name, event_payload)

    def emit(
        self,
        event_or_payload: Any = None,
        payload: Any = _MISSING,
    ) -> Any:
        event_name, event_payload = self._resolve_emit_call(event_or_payload, payload)

        def emit_coro() -> Coroutine[Any, Any, List[Any]]:
            return self._bus.emit(event_name, event_payload)

        try:
            asyncio.get_running_loop()
        except RuntimeError:
            return _run_coroutine_blocking(emit_coro)

        if self._caller_is_coroutine():
            return emit_coro()

        return _run_coroutine_blocking(emit_coro)

    def emit_now(
        self,
        event_or_payload: Any = None,
        payload: Any = _MISSING,
    ) -> List[Any]:
        event_name, event_payload = self._resolve_emit_call(event_or_payload, payload)

        def emit_coro() -> Coroutine[Any, Any, List[Any]]:
            return self._bus.emit(event_name, event_payload)

        try:
            asyncio.get_running_loop()
        except RuntimeError:
            return _run_coroutine_blocking(emit_coro)

        if self._caller_is_coroutine():
            raise RuntimeError(
                "emit_now() cannot be used from async functions; use await events.emit(...)."
            )

        return _run_coroutine_blocking(emit_coro)


def set_current_events_api(api: EventsAPI) -> None:
    _current_events_api.set(api)


def get_current_events_api() -> EventsAPI:
    api = _current_events_api.get()
    if api is None:
        raise RuntimeError(
            "No active events context. Use the injected `events` endpoint parameter "
            "or `api.events`."
        )
    return api


def peek_current_events_api() -> Optional[EventsAPI]:
    return _current_events_api.get()


def clear_current_events_api() -> None:
    _current_events_api.set(None)


def set_event_context(context: EventContext) -> None:
    _current_event_context.set(context)


def get_event_context() -> Optional[EventContext]:
    return _current_event_context.get()


def clear_event_context() -> None:
    _current_event_context.set(None)


__all__ = [
    "EventBus",
    "EventContext",
    "EventsAPI",
    "set_current_events_api",
    "get_current_events_api",
    "peek_current_events_api",
    "clear_current_events_api",
    "set_event_context",
    "get_event_context",
    "clear_event_context",
]
