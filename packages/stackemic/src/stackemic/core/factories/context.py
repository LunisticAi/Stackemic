from __future__ import annotations

import inspect
import threading
from dataclasses import dataclass
from typing import Any, Callable, Iterable, Iterator, List, Sequence, Tuple


@dataclass(frozen=True)
class LoopFrame:
    alias: str
    path: Tuple[str, ...]


_state = threading.local()


def _loop_stack() -> List[LoopFrame]:
    stack = getattr(_state, "loop_stack", None)
    if stack is None:
        stack = []
        _state.loop_stack = stack
    return stack


def _template_depth() -> int:
    return int(getattr(_state, "template_depth", 0) or 0)


def begin_template_capture() -> None:
    _state.template_depth = _template_depth() + 1


def end_template_capture() -> None:
    _state.template_depth = max(0, _template_depth() - 1)


def is_template_capture_active() -> bool:
    return _template_depth() > 0


def active_loop_frames() -> Tuple[LoopFrame, ...]:
    return tuple(_loop_stack())


class TemplateCapture:
    def __enter__(self) -> None:
        begin_template_capture()

    def __exit__(self, exc_type: object, exc: object, tb: object) -> None:
        end_template_capture()


class LoopCapture:
    def __init__(self, frame: LoopFrame):
        self.frame = frame

    def __enter__(self) -> None:
        _loop_stack().append(self.frame)

    def __exit__(self, exc_type: object, exc: object, tb: object) -> None:
        stack = _loop_stack()
        if stack and stack[-1] == self.frame:
            stack.pop()
            return
        try:
            stack.remove(self.frame)
        except ValueError:
            pass


def bind_decorated_function(fn: Callable[..., Any]) -> Callable[..., Any]:
    if not is_template_capture_active():
        return fn
    setattr(fn, "_stackemic_factory_loops", active_loop_frames())
    return fn


_MISSING = object()


def push_loop(frame: LoopFrame, module_globals: dict[str, Any] | None = None) -> Iterable[Any]:
    class _Loop:
        def __iter__(self) -> Iterator["TemplateSymbol"]:
            symbol = TemplateSymbol((frame.alias,))
            previous = _MISSING
            if module_globals is not None:
                previous = module_globals.get(frame.alias, _MISSING)
                module_globals[frame.alias] = symbol
            with LoopCapture(frame):
                try:
                    yield symbol
                finally:
                    if module_globals is not None:
                        if previous is _MISSING:
                            module_globals.pop(frame.alias, None)
                        else:
                            module_globals[frame.alias] = previous

    return _Loop()


def _is_dunder(name: str) -> bool:
    return name.startswith("__") and name.endswith("__")


def _singular(name: str) -> str:
    if name.endswith("ies") and len(name) > 3:
        return f"{name[:-3]}y"
    if name.endswith("s") and len(name) > 1:
        return name[:-1]
    return name


class TemplateSymbol:
    def __init__(self, path: Sequence[str]):
        self.path = tuple(path)

    def __getattr__(self, name: str) -> "TemplateSymbol":
        # Protocol probes such as copy.deepcopy look up dunder hooks; they are not
        # source fields and must not extend the template path.
        if _is_dunder(name):
            raise AttributeError(f"{type(self).__name__} has no attribute {name!r}")
        return TemplateSymbol((*self.path, name))

    def __iter__(self) -> Iterator[Any]:
        alias = _singular(self.path[-1])
        frame = LoopFrame(alias=alias, path=self.path)
        current_frame = inspect.currentframe()
        caller = current_frame.f_back if current_frame is not None else None
        module_globals = caller.f_globals if caller is not None else None
        return iter(push_loop(frame, module_globals=module_globals))

    def __str__(self) -> str:
        return "{" + ".".join(self.path) + "}"

    def __format__(self, format_spec: str) -> str:
        return str(self)

    def __repr__(self) -> str:
        return str(self)


class DataProxy:
    def __getattr__(self, name: str) -> TemplateSymbol:
        if _is_dunder(name):
            raise AttributeError(f"{type(self).__name__} has no attribute {name!r}")
        return TemplateSymbol(("data", name))
