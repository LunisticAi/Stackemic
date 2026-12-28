"""Request and process output redaction routers."""

from __future__ import annotations

import sys
import threading
from collections.abc import Iterable
from contextvars import ContextVar
from typing import Any

from . import state as _state
from .credentials import REDACTED_CREDENTIAL, _credential_byte_patterns, _is_word_byte
from .state import (
    _ACTIVE_PROCESS_SECRET_LOCK,
    _ACTIVE_STDERR_REDACTOR,
    _ACTIVE_STDERR_TARGET,
    _ACTIVE_STDOUT_REDACTOR,
    _ACTIVE_STDOUT_TARGET,
    _active_process_secrets_unlocked,
)

_OUTPUT_ROUTER_LOCK = threading.RLock()
_OUTPUT_ROUTER_USERS: dict[_RequestOutputRouter, int] = {}


class _StreamingCredentialRedactor:
    """Redact exact byte patterns across arbitrary write boundaries."""

    def __init__(self, patterns: tuple[tuple[bytes, bool], ...]) -> None:
        self._patterns = patterns
        self._pending = bytearray()
        self._previous_byte: int | None = None
        self._lock = threading.Lock()

    def feed(self, value: bytes) -> bytes:
        if not self._patterns:
            return value
        with self._lock:
            self._pending.extend(value)
            return self._drain(final=False)

    def finish(self, *, redact_incomplete: bool = False) -> bytes:
        with self._lock:
            return self._drain(
                final=True,
                redact_incomplete=redact_incomplete,
            )

    def reconfigure(self, patterns: tuple[tuple[bytes, bool], ...]) -> bytes:
        with self._lock:
            if set(self._patterns).issubset(patterns):
                self._patterns = patterns
                return b""
            rendered = self._drain(final=True, redact_incomplete=True)
            self._patterns = patterns
            return rendered

    def _drain(
        self,
        *,
        final: bool,
        redact_incomplete: bool = False,
    ) -> bytes:
        output = bytearray()
        cursor = 0
        previous = self._previous_byte
        pending_view = memoryview(self._pending)
        while cursor < len(self._pending):
            available = len(self._pending) - cursor
            matched: bytes | None = None
            wait_for_more = False
            redact_partial = False
            for pattern, requires_boundary in self._patterns:
                left_boundary = not _is_word_byte(previous)
                if (
                    available < len(pattern)
                    and pattern.startswith(pending_view[cursor:])
                    and (not requires_boundary or left_boundary)
                ):
                    if not final:
                        wait_for_more = True
                    elif redact_incomplete:
                        redact_partial = True
                    if wait_for_more or redact_partial:
                        break
                if not self._pending.startswith(pattern, cursor):
                    continue
                if requires_boundary:
                    if not left_boundary:
                        continue
                    next_index = cursor + len(pattern)
                    if next_index == len(self._pending):
                        if not final:
                            wait_for_more = True
                            break
                    elif _is_word_byte(self._pending[next_index]):
                        continue
                matched = pattern
                break
            if wait_for_more:
                break
            if redact_partial:
                output.extend(REDACTED_CREDENTIAL.encode("ascii"))
                previous = self._pending[-1]
                cursor = len(self._pending)
                break
            if matched is not None:
                output.extend(REDACTED_CREDENTIAL.encode("ascii"))
                cursor += len(matched)
                previous = matched[-1]
                continue
            current = self._pending[cursor]
            output.append(current)
            previous = current
            cursor += 1
        pending_view.release()
        del self._pending[:cursor]
        self._previous_byte = previous
        return bytes(output)


class _RouterRedactionState:
    """Keep a bounded streaming suffix for one request or writer thread."""

    def __init__(self) -> None:
        self.generation = -1
        self.redactor = _StreamingCredentialRedactor(())
        self.lock = threading.Lock()

    def feed(
        self,
        value: bytes,
        *,
        generation: int,
        patterns: tuple[tuple[bytes, bool], ...] | None,
    ) -> bytes:
        with self.lock:
            prefix = b""
            if self.generation != generation:
                prefix = self.redactor.reconfigure(patterns or ())
                self.generation = generation
            return prefix + self.redactor.feed(value)

    def finish(self, *, redact_incomplete: bool = False) -> bytes:
        with self.lock:
            return self.redactor.finish(redact_incomplete=redact_incomplete)


class _RequestOutputState:
    """Own request-local redaction state for every stream generation used."""

    def __init__(self) -> None:
        self._states: dict[_RequestOutputRouter, _RouterRedactionState] = {}
        self._lock = threading.RLock()

    def state_for(self, router: _RequestOutputRouter) -> _RouterRedactionState:
        state = self._states.get(router)
        if state is not None:
            return state
        with self._lock:
            state = self._states.get(router)
            if state is None:
                _retain_output_router(router)
                state = _RouterRedactionState()
                self._states[router] = state
            return state

    def finish(self) -> None:
        with self._lock:
            states = tuple(self._states.items())
            self._states.clear()
        cleanup_errors: list[BaseException] = []
        for router, state in states:
            try:
                router.finish_request_output(state)
            except BaseException as exc:
                cleanup_errors.append(exc)
            try:
                _release_output_router(router._stream_name, router)
            except BaseException as exc:
                cleanup_errors.append(exc)
        if cleanup_errors:
            raise cleanup_errors[0]


def _stream_is_closed(stream: Any) -> bool:
    if stream is None:
        return True
    try:
        return bool(getattr(stream, "closed", False))
    except BaseException:
        return True


class _RequestBinaryOutputRouter:
    """Route binary stream writes through the active request text target."""

    def __init__(
        self,
        delegate: Any,
        parent: _RequestOutputRouter,
    ) -> None:
        self._delegate = delegate
        self._parent = parent

    def write(self, value: bytes | bytearray | memoryview) -> int:
        raw = bytes(value)
        self._parent._route_bytes(raw)
        return len(raw)

    def writelines(
        self,
        values: Iterable[bytes | bytearray | memoryview],
    ) -> None:
        self.write(b"".join(bytes(value) for value in values))

    def flush(self) -> None:
        self._parent.flush()

    def __getattr__(self, name: str) -> Any:
        return getattr(self._delegate, name)


class _RequestOutputRouter:
    """Route writes by request context without redirecting another thread."""

    def __init__(
        self,
        stream_name: str,
        delegate: Any,
        target: ContextVar[Any | None],
        redactor: ContextVar[Any | None],
    ) -> None:
        self._stream_name = stream_name
        self._delegate = delegate
        self._target = target
        self._redactor = redactor
        self._encoding = str(getattr(delegate, "encoding", None) or "utf-8")
        self._process_redactors: dict[int, _RouterRedactionState] = {}
        self._process_redactors_lock = threading.RLock()
        delegate_buffer = getattr(delegate, "buffer", None)
        self._delegate_buffer = delegate_buffer
        self._buffer = (
            _RequestBinaryOutputRouter(
                delegate_buffer,
                self,
            )
            if delegate_buffer is not None
            else None
        )

    def write(self, value: str) -> int:
        self._route_bytes(value.encode(self._encoding, errors="surrogateescape"))
        return len(value)

    def writelines(self, values: Iterable[str]) -> None:
        self.write("".join(values))

    def flush(self) -> None:
        writer = self._target.get()
        if writer is not None:
            self._flush_stream(writer)
        else:
            self._flush_delegate()

    @property
    def buffer(self) -> _RequestBinaryOutputRouter:
        if self._buffer is None:
            raise AttributeError("buffer")
        return self._buffer

    def credential_patterns(
        self,
        secrets: tuple[str, ...],
    ) -> tuple[tuple[bytes, bool], ...]:
        return _credential_byte_patterns(secrets, self._encoding)

    def finish_request_output(self, state: _RouterRedactionState) -> None:
        self._emit_bytes(state.finish(redact_incomplete=True))
        self.flush()

    def finish_process_output(self) -> None:
        with self._process_redactors_lock:
            states = tuple(self._process_redactors.values())
            self._process_redactors.clear()
        for state in states:
            self._emit_delegate_bytes(state.finish(redact_incomplete=True))
        self._flush_delegate()

    def _route_bytes(self, value: bytes) -> None:
        request_state = self._redactor.get()
        router_state: _RouterRedactionState
        if isinstance(request_state, _RequestOutputState):
            request_local = True
            router_state = request_state.state_for(self)
        else:
            request_local = False
            router_state = self._process_state()
        with _ACTIVE_PROCESS_SECRET_LOCK:
            generation = _state._ACTIVE_PROCESS_SECRET_GENERATION
            patterns = (
                self.credential_patterns(_active_process_secrets_unlocked())
                if router_state.generation != generation
                else None
            )
            rendered = router_state.feed(
                value,
                generation=generation,
                patterns=patterns,
            )
        if request_local:
            self._emit_bytes(rendered)
        else:
            self._emit_delegate_bytes(rendered)

    def _process_state(self) -> _RouterRedactionState:
        thread_id = threading.get_ident()
        with self._process_redactors_lock:
            state = self._process_redactors.get(thread_id)
            if state is None:
                state = _RouterRedactionState()
                self._process_redactors[thread_id] = state
            return state

    def _emit_bytes(self, value: bytes) -> None:
        if not value:
            return
        writer = self._target.get()
        if writer is not None:
            rendered = value.decode(self._encoding, errors="surrogateescape")
            self._write_stream(writer, rendered)
            return
        self._emit_delegate_bytes(value)

    def _emit_delegate_bytes(self, value: bytes) -> None:
        if not value:
            return
        if self._delegate_is_closed():
            return
        if self._delegate_buffer is not None:
            try:
                self._delegate_buffer.write(value)
            except (OSError, ValueError):
                if not self._delegate_is_closed():
                    raise
        else:
            rendered = value.decode(self._encoding, errors="surrogateescape")
            self._write_stream(self._delegate, rendered)

    def _flush_delegate(self) -> None:
        if self._delegate_is_closed():
            return
        if self._delegate_buffer is not None:
            try:
                self._delegate_buffer.flush()
            except (OSError, ValueError):
                if not self._delegate_is_closed():
                    raise
        else:
            self._flush_stream(self._delegate)

    def _delegate_is_closed(self) -> bool:
        return _stream_is_closed(self._delegate) or (
            self._delegate_buffer is not None and _stream_is_closed(self._delegate_buffer)
        )

    @staticmethod
    def _write_stream(stream: Any, value: str) -> None:
        if _stream_is_closed(stream):
            return
        try:
            stream.write(value)
        except (OSError, ValueError):
            if not _stream_is_closed(stream):
                raise

    @staticmethod
    def _flush_stream(stream: Any) -> None:
        if _stream_is_closed(stream):
            return
        try:
            stream.flush()
        except (OSError, ValueError):
            if not _stream_is_closed(stream):
                raise

    def __getattr__(self, name: str) -> Any:
        return getattr(self._delegate, name)


class _OutputRouterLease:
    """Own one acquisition of exact stdout and stderr router generations."""

    def __init__(
        self,
        stdout: _RequestOutputRouter,
        stderr: _RequestOutputRouter,
    ) -> None:
        self.stdout = stdout
        self.stderr = stderr
        self.released = False


def _acquire_output_routers() -> _OutputRouterLease:
    with _OUTPUT_ROUTER_LOCK:
        stdout_router = _acquire_output_router(
            "stdout",
            _ACTIVE_STDOUT_TARGET,
            _ACTIVE_STDOUT_REDACTOR,
        )
        stderr_router = _acquire_output_router(
            "stderr",
            _ACTIVE_STDERR_TARGET,
            _ACTIVE_STDERR_REDACTOR,
        )
        return _OutputRouterLease(stdout_router, stderr_router)


def _acquire_output_router(
    stream_name: str,
    target: ContextVar[Any | None],
    redactor: ContextVar[Any | None],
) -> _RequestOutputRouter:
    current = getattr(sys, stream_name)
    if isinstance(current, _RequestOutputRouter):
        users = _OUTPUT_ROUTER_USERS.get(current)
        if users is not None and not current._delegate_is_closed():
            _OUTPUT_ROUTER_USERS[current] = users + 1
            return current
    delegate = _live_output_delegate(stream_name, current)
    router = _RequestOutputRouter(stream_name, delegate, target, redactor)
    _OUTPUT_ROUTER_USERS[router] = 1
    setattr(sys, stream_name, router)
    return router


def _retain_output_router(router: _RequestOutputRouter) -> None:
    with _OUTPUT_ROUTER_LOCK:
        users = _OUTPUT_ROUTER_USERS.get(router)
        if users is None:
            raise RuntimeError("Stackemic request output router has no active stream owner.")
        _OUTPUT_ROUTER_USERS[router] = users + 1


def _live_output_delegate(stream_name: str, current: Any) -> Any:
    candidate = current._delegate if isinstance(current, _RequestOutputRouter) else current
    if not _stream_is_closed(candidate):
        candidate_buffer = getattr(candidate, "buffer", None)
        if candidate_buffer is None or not _stream_is_closed(candidate_buffer):
            return candidate
    fallback = getattr(sys, f"__{stream_name}__", None)
    if not isinstance(fallback, _RequestOutputRouter) and not _stream_is_closed(fallback):
        fallback_buffer = getattr(fallback, "buffer", None)
        if fallback_buffer is None or not _stream_is_closed(fallback_buffer):
            return fallback
    return candidate


def _release_output_routers(lease: _OutputRouterLease) -> None:
    with _OUTPUT_ROUTER_LOCK:
        if lease.released:
            return
        lease.released = True
        cleanup_errors: list[BaseException] = []
        for stream_name, router in (
            ("stdout", lease.stdout),
            ("stderr", lease.stderr),
        ):
            try:
                _release_output_router(stream_name, router)
            except BaseException as exc:
                cleanup_errors.append(exc)
        if cleanup_errors:
            raise cleanup_errors[0]


def _release_output_router(
    stream_name: str,
    router: _RequestOutputRouter,
) -> None:
    with _OUTPUT_ROUTER_LOCK:
        users = _OUTPUT_ROUTER_USERS.get(router)
        if users is None:
            raise RuntimeError("Stackemic request output router lease has no active owner.")
        if users > 1:
            _OUTPUT_ROUTER_USERS[router] = users - 1
            return
        del _OUTPUT_ROUTER_USERS[router]
        try:
            router.finish_process_output()
        finally:
            _restore_retired_output_router(stream_name, router)


def _restore_retired_output_router(
    stream_name: str,
    router: _RequestOutputRouter,
) -> None:
    if getattr(sys, stream_name) is not router:
        return
    replacement = router._delegate
    if router._delegate_is_closed():
        replacement = _live_output_delegate(stream_name, router)
    if not _stream_is_closed(replacement):
        setattr(sys, stream_name, replacement)
