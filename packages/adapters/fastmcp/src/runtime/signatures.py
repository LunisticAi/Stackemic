"""FastMCP-native signature projection for managed components.

Graph parameter/annotation/default inspection lives in the shared SDK
argument resolver; this module keeps only the FastMCP-native projections
required to build Pydantic-compatible schemas: description-preserving public
parameter annotations and return-type compatibility.
"""

from __future__ import annotations

import copy
from typing import Any, get_type_hints

from pydantic.fields import FieldInfo
from typing_extensions import (
    Annotated,
    NotRequired,
    Required,
    TypedDict,
    get_args,
    get_origin,
    is_typeddict,
)


def public_argument_annotation(annotation: Any, description: str | None) -> Any:
    """Project one exposed parameter annotation with its public description.

    A resolved description is published as Pydantic field metadata: existing
    ``FieldInfo`` metadata is copied and only its description replaced, so
    authored constraints and every other ``Annotated`` item survive and
    authored metadata is never mutated or stacked with a second description.
    ``None`` (absent or explicitly suppressed) strips an inherited field
    description while keeping every constraint. Annotations stay unchanged
    when no description resolves and none is published.
    """
    if get_origin(annotation) is not Annotated:
        if description is None:
            return annotation
        return Annotated[(annotation, FieldInfo(description=description))]
    base, *metadata = get_args(annotation)
    field_infos = [item for item in metadata if isinstance(item, FieldInfo)]
    if not field_infos:
        if description is None:
            return annotation
        return Annotated[(base, *metadata, FieldInfo(description=description))]
    if all(getattr(item, "description", None) == description for item in field_infos):
        return annotation
    projected: list[Any] = []
    for item in metadata:
        if isinstance(item, FieldInfo):
            projected.append(_replaced_field_description(item, description))
        else:
            projected.append(item)
    return Annotated[(base, *projected)]


def _replaced_field_description(field: FieldInfo, description: str | None) -> FieldInfo:
    """Copy one ``FieldInfo`` and replace only its published description.

    The recorded description attribute must be updated together with the
    copy's recorded attribute set: Pydantic's model-schema build re-applies
    ``FieldInfo._attributes_set``, so a plain attribute write would republish
    an inherited or suppressed description.
    """
    projected = copy.copy(field)
    projected.description = description
    attributes = dict(getattr(projected, "_attributes_set", None) or {})
    if description is None:
        attributes.pop("description", None)
    else:
        attributes["description"] = description
    projected._attributes_set = attributes
    return projected


def fastmcp_return_annotation(annotation: Any) -> Any:
    """Project TypedDict through typing_extensions for Pydantic on Python 3.11."""
    if not is_typeddict(annotation):
        return annotation

    hints = get_type_hints(annotation, include_extras=True)
    required_keys = frozenset(getattr(annotation, "__required_keys__", ()))
    optional_keys = frozenset(getattr(annotation, "__optional_keys__", ()))
    if required_keys == hints.keys():
        fields = hints
        total = True
    elif optional_keys == hints.keys():
        fields = hints
        total = False
    else:
        fields = {
            name: Required[value] if name in required_keys else NotRequired[value]
            for name, value in hints.items()
        }
        total = False

    projected = TypedDict(annotation.__name__, fields, total=total)  # type: ignore[misc]
    projected.__module__ = annotation.__module__
    return projected


__all__ = ["fastmcp_return_annotation", "public_argument_annotation"]
