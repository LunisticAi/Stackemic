"""Registered Stackemic domain surfaces."""

from .project import Project
from .projects import Projects
from .runtime import Runtime

APP_STACKS = (Project, Projects, Runtime)

# The analysis endpoints use POST because their input is a body. They change nothing.
_READ_ONLY = {"annotations": {"readOnlyHint": True}}

# String selectors inherit the graph contract; single-entry dictionaries
# carry the flat resource projections that keep the stable public URIs.
DEVELOPER_ENDPOINTS = (
    {"Project.inspect": _READ_ONLY},
    {"Project.validate": _READ_ONLY},
    {"Project.explain_endpoint": _READ_ONLY},
    {"Project.graph_page": _READ_ONLY},
    {"Project.graph_search": _READ_ONLY},
    {"Project.graph_item": _READ_ONLY},
    "Projects.list",
    "Projects.get",
    "Runtime.apps",
    "Runtime.instances",
    "Runtime.status",
    "Runtime.logs",
    "Runtime.debug",
    {"Project.graph": {"resource": "stackemic://project/graph"}},
    {
        "Project.graph_manifest": {
            "resource": "stackemic://project/graph/manifest",
        },
    },
    {
        "Project.selected_graph": {
            "resource": "stackemic://project/graph/{project_id}",
        },
    },
    {
        "Project.selected_graph_manifest": {
            "resource": "stackemic://project/graph/manifest/{project_id}",
        },
    },
)

# Published only with ``--enable-runtime-control``.
CONTROL_ENDPOINTS = ("Runtime.start", "Runtime.stop", "Runtime.restart")

__all__ = [
    "APP_STACKS",
    "CONTROL_ENDPOINTS",
    "DEVELOPER_ENDPOINTS",
    "Project",
    "Projects",
    "Runtime",
]
