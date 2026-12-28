"""Canonical runtime and source annotation contracts."""

from .common import (
    AnnotationResolutionError,
    CanonicalAnnotation,
    UnresolvedReturnAnnotation,
    unwrap_field_annotation,
    unwrap_optional_annotation,
)
from .resolution import (
    endpoint_type_info,
    model_field_annotations,
    require_resolved_request_annotation,
)
from .runtime import (
    annotations_equivalent,
    canonical_runtime_annotation,
    field_request_annotation_compatible,
    render_annotation,
)
from .source import (
    canonical_source_annotation,
    source_annotations_equivalent,
    source_field_request_annotation_compatible,
)

__all__ = [
    "AnnotationResolutionError",
    "CanonicalAnnotation",
    "UnresolvedReturnAnnotation",
    "annotations_equivalent",
    "canonical_runtime_annotation",
    "canonical_source_annotation",
    "endpoint_type_info",
    "field_request_annotation_compatible",
    "model_field_annotations",
    "render_annotation",
    "require_resolved_request_annotation",
    "source_annotations_equivalent",
    "source_field_request_annotation_compatible",
    "unwrap_field_annotation",
    "unwrap_optional_annotation",
]
