"""Frames over one pipe between the main process and one worker.

A frame is a kind and its values. One thread reads, so the receiver sees frames
in the order of the sender. Requests use ``concurrent.futures.Future``, because
callers can be on any event loop or on none.
"""

from __future__ import annotations

import itertools
import logging
import multiprocessing
import pickle
import threading
from collections.abc import Callable
from concurrent.futures import Future
from multiprocessing.connection import Connection, wait
from typing import Any, Protocol

from stackemic._threads import isolated_thread

_LOGGER = logging.getLogger("stackemic.runtime.workers")
_HEADER_BYTES = 4
_CLOSE_TIMEOUT_SECONDS = 5.0


class LineClosed(ConnectionError):
    """The other side of a worker line is gone."""


class Codec(Protocol):
    def encode(self, value: Any) -> bytes: ...

    def decode(self, data: bytes) -> Any: ...

    def pin(self, obj: Any) -> None: ...

    def local_object(self, object_id: int) -> Any: ...


class _Reply(Future[Any]):
    def __init__(self, line: WorkerLine) -> None:
        super().__init__()
        self._line = line

    def result(self, timeout: float | None = None) -> Any:
        if not self.done() and self._line.on_reader_thread():
            raise RuntimeError(
                "A blocking wait for a reply on the reader thread of a worker line never ends."
            )
        return super().result(timeout)


class WorkerLine:
    """One side of the pipe.

    ``on_frame(kind, values)`` and ``on_closed()`` run on the reader thread, so
    they must not block. A ``request`` frame has the values
    ``(request_id, operation, args)`` and expects one ``reply``.
    """

    def __init__(
        self,
        connection: Connection,
        codec: Codec,
        *,
        on_frame: Callable[[str, tuple[Any, ...]], None],
        on_closed: Callable[[], None],
    ) -> None:
        self._connection = connection
        self._codec = codec
        self._on_frame = on_frame
        self._on_closed = on_closed
        self._send_lock = threading.Lock()
        self._lock = threading.Lock()
        self._pending: dict[int, _Reply] = {}
        self._request_ids = itertools.count(1)
        self._closed = False
        self._reader: threading.Thread | None = None
        self._wake_reader, self._wake_writer = multiprocessing.Pipe(duplex=False)

    @property
    def codec(self) -> Codec:
        return self._codec

    @property
    def closed(self) -> bool:
        with self._lock:
            return self._closed

    def on_reader_thread(self) -> bool:
        return threading.current_thread() is self._reader

    def start(self, name: str) -> None:
        self._reader = isolated_thread(self._read, name=name)
        self._reader.start()

    def send(self, kind: str, *values: Any) -> None:
        self._write(kind, None, self._codec.encode(values))

    def notify(self, operation: str, *args: Any) -> None:
        self.send("notify", operation, args)

    def request(self, operation: str, *args: Any) -> Future[Any]:
        request_id = next(self._request_ids)
        body = self._codec.encode((request_id, operation, args))
        future = _Reply(self)
        with self._lock:
            if self._closed:
                raise LineClosed("The worker line is closed.")
            self._pending[request_id] = future
        try:
            self._write("request", request_id, body)
        except BaseException:
            with self._lock:
                self._pending.pop(request_id, None)
            raise
        return future

    def reply(
        self, request_id: int, value: Any = None, *, error: BaseException | None = None
    ) -> None:
        try:
            body = self._codec.encode((error is None, value if error is None else error))
        except Exception as exc:
            subject = "value" if error is None else f"error {type(error).__name__}"
            body = self._codec.encode(
                (
                    False,
                    RuntimeError(f"The reply {subject} cannot be sent between processes: {exc}"),
                )
            )
        self._write("reply", request_id, body)

    def close(self) -> None:
        """Close this side. The reader thread closes the connection."""

        reader = self._reader
        if reader is None:
            self._finish()
            return
        with self._lock:
            already_closed = self._closed
            self._closed = True
        if not already_closed:
            try:
                self._wake_writer.send_bytes(b"")
            except OSError:
                pass
        if reader is not threading.current_thread():
            reader.join(_CLOSE_TIMEOUT_SECONDS)

    def _write(self, kind: str, request_id: int | None, body: bytes) -> None:
        header = pickle.dumps((kind, request_id))
        frame = len(header).to_bytes(_HEADER_BYTES, "big") + header + body
        with self._send_lock:
            if self.closed:
                raise LineClosed("The worker line is closed.")
            try:
                self._connection.send_bytes(frame)
            except (OSError, ValueError) as exc:
                raise LineClosed("The worker line is closed.") from exc

    def _read(self) -> None:
        try:
            while True:
                ready = wait([self._connection, self._wake_reader])
                if self._wake_reader in ready:
                    return
                self._receive(self._connection.recv_bytes())
        except (EOFError, OSError):
            return
        finally:
            self._finish()

    def _receive(self, frame: bytes) -> None:
        start = _HEADER_BYTES + int.from_bytes(frame[:_HEADER_BYTES], "big")
        kind, request_id = pickle.loads(frame[_HEADER_BYTES:start])
        try:
            values = self._codec.decode(frame[start:])
        except Exception as exc:
            _LOGGER.error("A worker frame of kind %r cannot be read", kind, exc_info=True)
            error = RuntimeError(f"A value cannot be read from the other process: {exc}")
            if kind == "reply":
                self._resolve(request_id, False, error)
            elif kind == "request":
                self.reply(request_id, error=error)
            else:
                self._dispatch("unreadable", (kind, error))
            return
        if kind == "reply":
            self._resolve(request_id, *values)
        else:
            self._dispatch(kind, values)

    def _resolve(self, request_id: int, succeeded: bool, value: Any) -> None:
        with self._lock:
            future = self._pending.pop(request_id, None)
        if future is None or not future.set_running_or_notify_cancel():
            return
        if succeeded:
            future.set_result(value)
        else:
            future.set_exception(value)

    def _dispatch(self, kind: str, values: tuple[Any, ...]) -> None:
        try:
            self._on_frame(kind, values)
        except Exception:
            _LOGGER.error("A worker frame of kind %r failed", kind, exc_info=True)

    def _finish(self) -> None:
        with self._lock:
            self._closed = True
            pending = tuple(self._pending.values())
            self._pending.clear()
        for future in pending:
            if future.set_running_or_notify_cancel():
                future.set_exception(LineClosed("The other process is gone."))
        with self._send_lock:
            self._connection.close()
        self._wake_reader.close()
        self._wake_writer.close()
        self._on_closed()


__all__ = ["Codec", "LineClosed", "WorkerLine"]
