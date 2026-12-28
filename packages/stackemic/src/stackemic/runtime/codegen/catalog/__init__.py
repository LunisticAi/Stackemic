"""Runtime catalog/cache boundary."""

from .cache import cache_project_json_by_key, get_project_cache_dir_by_key, load_project_meta_by_key
from .projects import loadArtifacts
from .runtime_project import RuntimeProjectRef, build_runtime_project_ref
from .runtime_registry import (
    build_runtime_instance_id,
    iter_runtime_instances,
    set_runtime_artifact_signal,
    touch_runtime_instance,
    validate_loopback_origin,
)

__all__ = [
    "get_project_cache_dir_by_key",
    "load_project_meta_by_key",
    "cache_project_json_by_key",
    "loadArtifacts",
    "RuntimeProjectRef",
    "build_runtime_project_ref",
    "build_runtime_instance_id",
    "iter_runtime_instances",
    "set_runtime_artifact_signal",
    "touch_runtime_instance",
    "validate_loopback_origin",
]
