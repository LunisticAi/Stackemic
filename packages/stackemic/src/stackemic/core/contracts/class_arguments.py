"""Accept a class where an option takes an object: ``orbits=[Git]`` is ``orbits=[Git()]``."""

from __future__ import annotations

import inspect
from typing import Any


def object_from_class(value: Any, *, option: str, base: type[Any] | None = None) -> Any:
    """Return ``value``, or a new object when ``value`` is a class of the expected kind.

    The kind is ``base``, or any class with a ``build`` method when ``base`` is ``None``.
    Another class comes back unchanged, so the caller refuses it with its own error.
    """
    if not isinstance(value, type):
        return value
    if not (issubclass(value, base) if base else callable(getattr(value, "build", None))):
        return value
    if option != "disabled_plugins" and getattr(
        value, "__stackemic_provider_requires_configuration__", False
    ):
        raise TypeError(
            f"{option}=: {value.__name__} needs its configuration. Write {value.__name__}(...)."
        )
    missing = _required_options(value)
    if missing:
        example = ", ".join(f"{name}=..." for name in missing)
        raise TypeError(
            f"{option}=: {value.__name__} needs {', '.join(missing)}. "
            f"Write {value.__name__}({example})."
        )
    return value()


def _required_options(cls: type[Any]) -> list[str]:
    try:
        parameters = inspect.signature(cls).parameters.values()
    except ValueError:  # The class has no readable signature: its constructor decides.
        return []
    return [
        parameter.name
        for parameter in parameters
        if parameter.default is parameter.empty
        and parameter.kind not in (parameter.VAR_POSITIONAL, parameter.VAR_KEYWORD)
    ]


__all__ = ["object_from_class"]
