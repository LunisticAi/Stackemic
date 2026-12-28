from __future__ import annotations

import importlib
import sys

import pytest

STANDARD_PLUGIN_EXPORTS = {
    "stackemic.plugins.audit": "Audit",
    "stackemic.plugins.events": "Events",
    "stackemic.plugins.logging": "Logging",
    "stackemic.plugins.middleware": "Middleware",
    "stackemic.plugins.ratelimit": "RateLimit",
    "stackemic.plugins.soft_delete": "SoftDelete",
    "stackemic.plugins.timestamps": "Timestamps",
}


REMOVED_LEGACY_MODULES = (
    "stackemic.plugins.builtin",
    "stackemic.plugins.builtin.background",
    "stackemic.plugins.builtin.audit",
    "stackemic.plugins.builtin.events",
    "stackemic.plugins.builtin.logging",
    "stackemic.plugins.builtin.middleware",
    "stackemic.plugins.builtin.ratelimit",
    "stackemic.plugins.builtin.soft_delete",
    "stackemic.plugins.builtin.timestamps",
    "stackemic.plugins.background",
    "stackemic.plugins.default",
    "stackemic.plugins.extra",
)


def test_standard_plugins_are_canonical_import_surface() -> None:
    for module_name, export_name in STANDARD_PLUGIN_EXPORTS.items():
        module = importlib.import_module(module_name)
        assert getattr(module, export_name).__name__ == export_name


def test_removed_legacy_plugin_modules_do_not_import() -> None:
    for module_name in REMOVED_LEGACY_MODULES:
        sys.modules.pop(module_name, None)
        with pytest.raises(ModuleNotFoundError):
            importlib.import_module(module_name)
