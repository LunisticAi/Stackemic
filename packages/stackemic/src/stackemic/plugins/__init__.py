"""Stackemic plugin system."""

from pkgutil import extend_path

from .manager import PluginManager
from .sdk import (
    ModelAugmentation,
    Plugin,
    PluginContext,
    PluginContribution,
    PluginScope,
    PrivateMethodBinding,
    PrivateMethodInvoker,
    ReadinessCheck,
    is_plugin_instance,
)

__path__ = extend_path(__path__, __name__)

__all__ = [
    # SDK contracts
    "PrivateMethodBinding",
    "PrivateMethodInvoker",
    "ModelAugmentation",
    "Plugin",
    "PluginContext",
    "PluginContribution",
    "PluginManager",
    "PluginScope",
    "ReadinessCheck",
    "is_plugin_instance",
]
