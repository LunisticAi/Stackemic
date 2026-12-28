import contextvars
import os
from contextlib import contextmanager
from typing import Any, Dict, Iterator

from .stream_context import StreamingContext

_STATE: contextvars.ContextVar[Dict[str, Any] | None] = contextvars.ContextVar(
    "stackemic_stream_state", default=None
)


class _StreamProxy:
    @property
    def state(self) -> Dict[str, Any]:
        state = _STATE.get()
        if state is None:
            raise RuntimeError("Stream requires an active streaming endpoint.")
        return state

    def __getitem__(self, key: str) -> Any:
        return self.state[key]

    def __setitem__(self, key: str, value: Any) -> None:
        self.state[key] = value

    def __delitem__(self, key: str) -> None:
        del self.state[key]

    def __contains__(self, key: str) -> bool:
        return key in self.state

    def get(self, key: str, default: Any = None) -> Any:
        return self.state.get(key, default)

    def setdefault(self, key: str, default: Any = None) -> Any:
        return self.state.setdefault(key, default)

    def update(self, other: Dict[str, Any]) -> None:
        self.state.update(other)

    def clear(self) -> None:
        self.state.clear()


Stream = _StreamProxy()


@contextmanager
def stream_context() -> Iterator[None]:
    """Keep fresh state for one response and restore its caller on every exit."""
    token = _STATE.set({})
    try:
        yield
    finally:
        _STATE.reset(token)


def bind_session_across_yields(result: Any, session_proxy: Any) -> Any:
    try:
        if session_proxy is None or not hasattr(session_proxy, "get"):
            return result
        if os.getenv("STACKEMIC_ADAPTER_BINDS_STREAM") == "1":
            return result
        bound_db = session_proxy.get()
    except Exception:
        bound_db = None
    if bound_db is None:
        return result

    try:
        if hasattr(result, "__aiter__") or hasattr(result, "__iter__"):
            return StreamingContext(result, bound_db, session_proxy)
    except Exception:
        pass

    return result


def is_streaming_active() -> bool:
    return _STATE.get() is not None
