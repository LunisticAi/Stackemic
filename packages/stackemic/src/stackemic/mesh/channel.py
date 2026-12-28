"""A message channel over one peer stream: text, bytes, and a close code with a reason."""

from __future__ import annotations

import asyncio
import json
from dataclasses import dataclass
from typing import Any, AsyncIterator, Callable, Literal

from .errors import NetworkError, PeerStreamClosed, PeerUnavailableError
from .framing import (
    CLOSE_ABNORMAL,
    CLOSE_GOING_AWAY,
    CLOSE_IDLE,
    CLOSE_INTERNAL,
    CLOSE_NORMAL,
    CLOSE_PROTOCOL,
    FRAME_BYTES,
    FRAME_CLOSE,
    FRAME_TEXT,
    decode_close,
    encode_close,
    encode_frame,
    read_frame,
)
from .loop import run_on_loop
from .transport import PeerStream

_QUIET = frozenset({CLOSE_NORMAL, CLOSE_GOING_AWAY})


@dataclass(frozen=True)
class PeerMessage:
    kind: Literal["text", "bytes"]
    data: str | bytes


@dataclass(frozen=True)
class PeerEvent:
    """One server-sent event of a streaming route: its ``event`` name and decoded ``data``."""

    event: str | None
    data: Any


class PeerChannel:
    """One open peer stream. Sends may run while another task receives.

    The channel belongs to the event loop that opened it. A caller on another loop, such as an
    endpoint on the execution portal, may use every method: the work runs on the owner loop.
    """

    def __init__(
        self,
        stream: PeerStream,
        *,
        node_id: str,
        max_bytes: int,
        path: Callable[[], str],
        idle_timeout: float | None = None,
        on_close: Callable[["PeerChannel"], None] | None = None,
    ) -> None:
        self._stream = stream
        self.node_id = node_id
        self._max_bytes = max_bytes
        self._path = path
        self._idle_timeout = idle_timeout
        self._on_close = on_close
        self._loop = asyncio.get_running_loop()
        self._send_lock = asyncio.Lock()
        self._sent_close = False
        self.close_code: int | None = None
        self.close_reason: str | None = None

    @property
    def path(self) -> str:
        return self._path()

    @property
    def closed(self) -> bool:
        return self.close_code is not None

    def _ended(self, code: int, reason: str) -> PeerStreamClosed:
        if self.close_code is None:
            self.close_code, self.close_reason = code, reason
            if self._on_close is not None:
                self._on_close(self)
        return PeerStreamClosed(code, reason)

    async def _send_frame(self, kind: int, payload: bytes) -> None:
        if self.closed or self._sent_close:
            raise PeerStreamClosed(self.close_code or CLOSE_NORMAL, self.close_reason or "closed")
        if len(payload) > self._max_bytes:
            raise ValueError(f"a peer stream message may have at most {self._max_bytes} bytes")
        async with self._send_lock:
            await self._stream.send(encode_frame(kind, payload))

    async def send_text(self, text: str) -> None:
        payload = text.encode("utf-8")
        await run_on_loop(self._loop, lambda: self._send_frame(FRAME_TEXT, payload))

    async def send_bytes(self, data: bytes) -> None:
        payload = bytes(data)
        await run_on_loop(self._loop, lambda: self._send_frame(FRAME_BYTES, payload))

    async def receive(self) -> PeerMessage:
        return await run_on_loop(self._loop, self._receive)

    async def _receive(self) -> PeerMessage:
        if self.closed:
            raise PeerStreamClosed(self.close_code or CLOSE_NORMAL, self.close_reason or "")
        try:
            async with asyncio.timeout(self._idle_timeout):
                frame = await read_frame(self._stream, max_bytes=self._max_bytes)
        except asyncio.TimeoutError:
            await self._stream.reset(CLOSE_IDLE)
            raise self._ended(CLOSE_IDLE, "idle") from None
        except PeerStreamClosed as closed:
            raise self._ended(closed.close_code, closed.reason) from None
        except PeerUnavailableError as error:
            raise self._ended(CLOSE_ABNORMAL, str(error)) from None
        if frame is None:
            raise self._ended(CLOSE_ABNORMAL, "stream ended without a close frame")
        kind, payload = frame
        if kind == FRAME_TEXT:
            try:
                return PeerMessage("text", payload.decode("utf-8"))
            except UnicodeDecodeError:
                await self._close(CLOSE_PROTOCOL, "invalid UTF-8")
                raise self._ended(CLOSE_PROTOCOL, "invalid UTF-8") from None
        if kind == FRAME_BYTES:
            return PeerMessage("bytes", payload)
        if kind == FRAME_CLOSE:
            code, reason = decode_close(payload)
            if not self._sent_close:
                await self._finish_with(code, reason)
            raise self._ended(code, reason)
        await self._abort(CLOSE_INTERNAL)
        raise self._ended(CLOSE_INTERNAL, "unexpected frame")

    async def _finish_with(self, code: int, reason: str) -> None:
        self._sent_close = True
        try:
            async with self._send_lock:
                await self._stream.send(encode_close(code, reason))
                await self._stream.finish()
        except NetworkError:
            pass

    async def close(self, code: int = CLOSE_NORMAL, reason: str = "") -> None:
        await run_on_loop(self._loop, lambda: self._close(code, reason))

    async def _close(self, code: int, reason: str) -> None:
        if self.closed or self._sent_close:
            return
        await self._finish_with(code, reason)
        self._ended(code, reason)

    async def abort(self, code: int = CLOSE_GOING_AWAY) -> None:
        await run_on_loop(self._loop, lambda: self._abort(code))

    async def _abort(self, code: int) -> None:
        if self.closed:
            return
        await self._stream.reset(code)
        await self._stream.stop(code)
        self._ended(code, "aborted")

    def __aiter__(self) -> AsyncIterator[PeerMessage]:
        return self._messages()

    async def _messages(self) -> AsyncIterator[PeerMessage]:
        while True:
            try:
                yield await self.receive()
            except PeerStreamClosed as closed:
                if closed.close_code in _QUIET:
                    return
                raise

    async def events(self) -> AsyncIterator[PeerEvent]:
        """Decode the server-sent events of a streaming route, one per text message."""

        async for message in self:
            if message.kind != "text":
                continue
            name: str | None = None
            data_lines: list[str] = []
            for line in str(message.data).splitlines():
                if line.startswith("event:"):
                    name = line[6:].strip()
                elif line.startswith("data:"):
                    data_lines.append(line[5:].lstrip())
            if not data_lines:
                continue
            text = "\n".join(data_lines)
            try:
                data: Any = json.loads(text)
            except ValueError:
                data = text
            yield PeerEvent(name, data)

    async def __aenter__(self) -> "PeerChannel":
        return self

    async def __aexit__(self, kind: Any, error: Any, traceback: Any) -> None:
        if error is None:
            await self.close()
        else:
            await self.close(CLOSE_INTERNAL, type(error).__name__)


__all__ = ["PeerChannel", "PeerEvent", "PeerMessage"]
