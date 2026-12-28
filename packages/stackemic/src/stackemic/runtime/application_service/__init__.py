"""Persistent local runtime for installed Stackemic applications.

The process client, supervisor control, and startup coordination need psutil.
The package exports them lazily, so the in-process core can import stateless
helpers such as ``paths`` and ``identity`` without loading psutil.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from ..._lazy_exports import lazy_exports

if TYPE_CHECKING:
    from .app_registry import infer_app_name
    from .client import (
        ApplicationRuntimeAddressInUse,
        ApplicationRuntimeBusy,
        ApplicationRuntimeClient,
        ApplicationRuntimeCliTimeout,
        ApplicationRuntimeConflict,
        ApplicationRuntimeIdentityConflict,
        ApplicationRuntimeOverloaded,
        ApplicationRuntimeStaleClient,
        ApplicationRuntimeStopping,
        ApplicationRuntimeUnreachable,
        CliInvocation,
        CliInvocationResult,
        MCPRuntimeTarget,
        RuntimeObservation,
        RuntimeStatus,
    )
    from .control import (
        ApplicationRuntimeControlError,
        disable_application_runtime,
        enable_application_runtime,
        stop_application_runtime,
    )
    from .disabled import ApplicationRuntimeDisabled
    from .errors import ApplicationRuntimeError, ApplicationRuntimeStartupError
    from .installation_state import application_installation_states, path_state
    from .maintenance import (
        MaintenanceLease,
        MaintenanceLeaseError,
        acquire_maintenance_lease,
        maintenance_lease,
    )
    from .paths import service_info_file
    from .upgrade import CandidateRuntimeUpgrade, candidate_runtime_upgrade

_EXPORTS = {
    "application_installation_states": ".installation_state:application_installation_states",
    "path_state": ".installation_state:path_state",
    "service_info_file": ".paths:service_info_file",
    "ApplicationRuntimeBusy": ".client:ApplicationRuntimeBusy",
    "ApplicationRuntimeClient": ".client:ApplicationRuntimeClient",
    "ApplicationRuntimeCliTimeout": ".client:ApplicationRuntimeCliTimeout",
    "ApplicationRuntimeAddressInUse": ".client:ApplicationRuntimeAddressInUse",
    "ApplicationRuntimeConflict": ".client:ApplicationRuntimeConflict",
    "ApplicationRuntimeControlError": ".control:ApplicationRuntimeControlError",
    "ApplicationRuntimeDisabled": ".disabled:ApplicationRuntimeDisabled",
    "ApplicationRuntimeError": ".errors:ApplicationRuntimeError",
    "ApplicationRuntimeOverloaded": ".client:ApplicationRuntimeOverloaded",
    "ApplicationRuntimeIdentityConflict": ".client:ApplicationRuntimeIdentityConflict",
    "ApplicationRuntimeStaleClient": ".client:ApplicationRuntimeStaleClient",
    "ApplicationRuntimeStartupError": ".errors:ApplicationRuntimeStartupError",
    "ApplicationRuntimeStopping": ".client:ApplicationRuntimeStopping",
    "ApplicationRuntimeUnreachable": ".client:ApplicationRuntimeUnreachable",
    "CliInvocation": ".client:CliInvocation",
    "CliInvocationResult": ".client:CliInvocationResult",
    "CandidateRuntimeUpgrade": ".upgrade:CandidateRuntimeUpgrade",
    "MCPRuntimeTarget": ".client:MCPRuntimeTarget",
    "MaintenanceLease": ".maintenance:MaintenanceLease",
    "MaintenanceLeaseError": ".maintenance:MaintenanceLeaseError",
    "RuntimeObservation": ".client:RuntimeObservation",
    "RuntimeStatus": ".client:RuntimeStatus",
    "acquire_maintenance_lease": ".maintenance:acquire_maintenance_lease",
    "maintenance_lease": ".maintenance:maintenance_lease",
    "candidate_runtime_upgrade": ".upgrade:candidate_runtime_upgrade",
    "disable_application_runtime": ".control:disable_application_runtime",
    "enable_application_runtime": ".control:enable_application_runtime",
    "infer_app_name": ".app_registry:infer_app_name",
    "stop_application_runtime": ".control:stop_application_runtime",
}

__all__ = [
    "ApplicationRuntimeBusy",
    "ApplicationRuntimeClient",
    "ApplicationRuntimeCliTimeout",
    "ApplicationRuntimeAddressInUse",
    "ApplicationRuntimeConflict",
    "ApplicationRuntimeControlError",
    "ApplicationRuntimeDisabled",
    "ApplicationRuntimeError",
    "ApplicationRuntimeOverloaded",
    "ApplicationRuntimeIdentityConflict",
    "ApplicationRuntimeStaleClient",
    "ApplicationRuntimeStartupError",
    "ApplicationRuntimeStopping",
    "ApplicationRuntimeUnreachable",
    "CliInvocation",
    "CliInvocationResult",
    "CandidateRuntimeUpgrade",
    "MCPRuntimeTarget",
    "MaintenanceLease",
    "MaintenanceLeaseError",
    "RuntimeObservation",
    "RuntimeStatus",
    "acquire_maintenance_lease",
    "maintenance_lease",
    "application_installation_states",
    "candidate_runtime_upgrade",
    "disable_application_runtime",
    "enable_application_runtime",
    "infer_app_name",
    "path_state",
    "service_info_file",
    "stop_application_runtime",
]

__getattr__, __dir__ = lazy_exports(__name__, _EXPORTS)
