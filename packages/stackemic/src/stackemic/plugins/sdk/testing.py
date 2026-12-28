from __future__ import annotations

from .plugin import Plugin


def is_plugin_instance(value: object) -> bool:
    return not isinstance(value, type) and isinstance(value, Plugin)
