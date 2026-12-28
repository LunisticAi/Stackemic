"""Shared base of the packaged Orbits.

Each packaged Orbit is its own distribution that adds ``stackemic.orbits.<name>``.
"""

from pkgutil import extend_path

from .clients import OrbitClient, cancellation_requested, threaded
from .paths import PathScope, WorkspaceRoot
from .programs import RequiredProgram
from .workspace import OrbitRequest, WorkspaceOrbit, WorkspaceSource

__path__ = extend_path(__path__, __name__)

__all__ = [
    "OrbitClient",
    "OrbitRequest",
    "PathScope",
    "RequiredProgram",
    "WorkspaceOrbit",
    "WorkspaceRoot",
    "WorkspaceSource",
    "cancellation_requested",
    "threaded",
]
