from stackemic.core.contracts.changes import RowChange
from stackemic.core.contracts.plugin_usage import PluginUsage, record_plugin_usage
from stackemic.core.contracts.requirements import Requirement

from .client_surfaces import ClientSurfaceContext, ClientSurfaceContribution
from .context import PluginContext, PluginScope
from .contribution import (
    CallContext,
    ChangeHook,
    DataScope,
    MainProcessState,
    ModelAugmentation,
    NetworkTask,
    PluginContribution,
    PluginTable,
    PrivateMethodBinding,
    PrivateMethodInvoker,
    ReadinessCheck,
)
from .discovery import (
    PLUGIN_ENTRY_POINT_GROUP,
    PluginConfigurationError,
    PluginProvider,
    PluginProviderMetadata,
    PluginState,
    PluginStateStatus,
    discover_plugin_providers,
    plugin_identity,
    plugin_provider,
    plugin_usage,
)
from .options import (
    ConfiguredPlugin,
    ConfiguredRecord,
    OptionSpec,
    option,
    plugin_configuration_fingerprint,
    plugin_options,
    to_option_payload,
)
from .plugin import Plugin
from .testing import is_plugin_instance

__all__ = [
    "ConfiguredPlugin",
    "ConfiguredRecord",
    "ClientSurfaceContext",
    "ClientSurfaceContribution",
    "CallContext",
    "ChangeHook",
    "MainProcessState",
    "DataScope",
    "PrivateMethodBinding",
    "PrivateMethodInvoker",
    "ModelAugmentation",
    "OptionSpec",
    "Plugin",
    "PluginContext",
    "PluginConfigurationError",
    "PluginProvider",
    "PluginProviderMetadata",
    "PluginContribution",
    "PluginScope",
    "PluginTable",
    "RowChange",
    "NetworkTask",
    "PluginState",
    "PluginStateStatus",
    "PluginUsage",
    "PLUGIN_ENTRY_POINT_GROUP",
    "ReadinessCheck",
    "Requirement",
    "discover_plugin_providers",
    "is_plugin_instance",
    "option",
    "plugin_configuration_fingerprint",
    "plugin_identity",
    "plugin_provider",
    "plugin_options",
    "plugin_usage",
    "record_plugin_usage",
    "to_option_payload",
]
