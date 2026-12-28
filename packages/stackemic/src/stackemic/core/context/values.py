from __future__ import annotations

from typing import Any, Mapping


class ContextBuildError(TypeError):
    """Raised when endpoint context values cannot be normalized into a Ctx."""


class Ctx(dict):
    """Dict-compatible request context with attribute access and nested conversion."""

    def __init__(self, *args: Any, **kwargs: Any) -> None:  # noqa: D401
        super().__init__()
        for key, value in dict(*args, **kwargs).items():
            self[key] = to_ctx(value)

    def __getattr__(self, name: str) -> Any:
        if name in self:
            return self[name]
        raise AttributeError(name)

    def __setattr__(self, name: str, value: Any) -> None:
        if name.startswith("_"):
            super().__setattr__(name, value)
            return
        self[name] = to_ctx(value)

    def copy(self) -> "Ctx":
        return Ctx({k: to_ctx(v) for k, v in self.items()})


def to_ctx(value: Any) -> Any:
    if isinstance(value, Ctx):
        return value.copy()
    if isinstance(value, Mapping):
        return Ctx({k: to_ctx(v) for k, v in value.items()})
    if isinstance(value, list):
        return [to_ctx(v) for v in value]
    if isinstance(value, tuple):
        return tuple(to_ctx(v) for v in value)
    if callable(value):
        return value
    return value


def merge_ctx(*sources: Mapping[str, Any] | None) -> Ctx:
    merged: dict[str, Any] = {}
    for source in sources:
        if source is None:
            continue
        if not isinstance(source, Mapping):
            raise ContextBuildError("Context merges must use mappings.")
        for key, value in source.items():
            merged[key] = to_ctx(value)
    return Ctx(merged)
