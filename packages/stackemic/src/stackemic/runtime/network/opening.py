"""An awaitable that is also an async context manager, for objects that open over the network."""

from __future__ import annotations

from typing import (
    TYPE_CHECKING,
    Any,
    AsyncIterator,
    Awaitable,
    Callable,
    Generator,
    Generic,
    TypeVar,
    cast,
)

from stackemic.mesh import PeerCallError

if TYPE_CHECKING:
    from stackemic.mesh import PeerChannel, PeerEvent

T = TypeVar("T")


class PeerOpening(Generic[T]):
    """``await opening`` returns the opened object; ``async with opening as x`` also closes it."""

    def __init__(self, opener: Callable[[], Awaitable[T]]) -> None:
        self._opener = opener
        self._opened: T | None = None

    async def _open(self) -> T:
        if self._opened is None:
            self._opened = await self._opener()
        return self._opened

    def __await__(self) -> Generator[Any, None, T]:
        return self._open().__await__()

    async def __aenter__(self) -> T:
        opened = await self._open()
        return cast(T, await opened.__aenter__())  # type: ignore[attr-defined]

    async def __aexit__(self, *exc: Any) -> Any:
        assert self._opened is not None
        return await self._opened.__aexit__(*exc)  # type: ignore[attr-defined]


class PeerValueStream:
    """The values of a remote SSE route, in order.

    The stream yields the decoded data of each event. An ``error`` event raises
    ``PeerCallError`` with the code, message, and status of the remote failure. Closing the
    stream closes the peer channel.
    """

    def __init__(self, channel: "PeerChannel") -> None:
        self._channel = channel
        self._events: AsyncIterator["PeerEvent"] | None = None

    def __aiter__(self) -> "PeerValueStream":
        return self

    async def __anext__(self) -> Any:
        if self._events is None:
            self._events = self._channel.events()
        event = await self._events.__anext__()
        if event.event != "error":
            return event.data
        await self.aclose()
        data = event.data if isinstance(event.data, dict) else {}
        detail = data.get("detail")
        detail = detail if isinstance(detail, dict) else {}
        raise PeerCallError(
            str(detail.get("code") or "stream_failed"),
            str(detail.get("message") or "Execution stream failed"),
            int(detail.get("status") or 500),
        )

    async def aclose(self) -> None:
        await self._channel.close()

    async def __aenter__(self) -> "PeerValueStream":
        return self

    async def __aexit__(self, kind: Any, error: Any, traceback: Any) -> None:
        await self._channel.__aexit__(kind, error, traceback)


__all__ = ["PeerOpening", "PeerValueStream"]
