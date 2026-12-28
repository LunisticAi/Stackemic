from __future__ import annotations

import hashlib
import inspect
import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, Mapping, Sequence, Tuple, Type, cast

from ..models.base import BaseModel
from ..stacks.artefact import Artefact
from ..stacks.orbit import Orbit
from .attributes import (
    FactoryExpansionError,
    TemplateAttributes,
    expand_frames,
    get_attr,
    render,
    slug,
)
from .base import Factory, OrbitTemplate, StackTemplate
from .context import LoopFrame
from .dynamic import DynamicStackImport
from .import_cache import DynamicImportSelectionError, load_dynamic_stack


@dataclass(frozen=True)
class FactoryExpansion:
    stacks: tuple[type[Any], ...]
    orbits: tuple[Orbit, ...]
    data: Any = None


def _build_generated_orbit(
    template: OrbitTemplate,
    *,
    data: Any,
    env: Mapping[str, Any],
) -> Orbit:
    orbit_cls = template.cls
    return Orbit(
        slug=render(getattr(orbit_cls, "slug"), data=data, env=env),
        stacks=render(getattr(orbit_cls, "stacks", ()), data=data, env=env),
        factories=render(getattr(orbit_cls, "factories", ()), data=data, env=env),
        plugins=render(getattr(orbit_cls, "plugins", ()), data=data, env=env),
        ctx=render(getattr(orbit_cls, "ctx", None), data=data, env=env),
        requirements=render(getattr(orbit_cls, "requirements", ()), data=data, env=env),
        metadata=render(getattr(orbit_cls, "metadata", {}), data=data, env=env),
    )


def _canonical_enrichment_shape(
    annotations: Mapping[str, Any],
    endpoint_names: Sequence[str],
    table_name: str,
) -> str:
    canonical_annotations = {
        name: repr(annotation) for name, annotation in sorted(annotations.items())
    }
    shape = {
        "annotations": canonical_annotations,
        "endpoint_names": sorted(endpoint_names),
        "tablename": table_name,
    }
    return json.dumps(shape, sort_keys=True, separators=(",", ":"))


def _error_template(
    token: Any,
    *,
    path: str,
    rule: str,
    message: str,
    candidates: Sequence[str] = (),
) -> FactoryExpansionError:
    candidate_text = ", ".join(sorted(candidates)) if candidates else "none"
    return FactoryExpansionError(
        f"Dynamic import for template '{getattr(token, '__name__', 'Template')}' failed "
        f"(path={path}, rule={rule}, candidates={candidate_text}): {message}"
    )


def _resolve_dynamic_path(
    rendered_path: str,
    *,
    factory_cls: Type[Factory],
) -> str:
    candidate = Path(rendered_path)
    if candidate.is_absolute():
        return str(candidate)

    source_file = inspect.getsourcefile(factory_cls)
    if source_file is None:
        module = inspect.getmodule(factory_cls)
        source_file = getattr(module, "__file__", None)
    if source_file is None:
        raise FactoryExpansionError(
            f"Dynamic path '{rendered_path}' for {factory_cls.__name__} is relative but "
            "the factory module has no filesystem location."
        )

    return str(Path(source_file).resolve().parent / candidate)


def _validate_dynamic_base(
    imported_cls: Type[Any],
    *,
    path: str,
    token: DynamicStackImport,
) -> None:
    if not isinstance(imported_cls, type):
        raise _error_template(
            token,
            path=path,
            rule="stack-shape",
            message=f"Resolved export is not a class (got {type(imported_cls)!r}).",
        )

    if issubclass(imported_cls, Factory):
        raise _error_template(
            token,
            path=path,
            rule="not-a-factory",
            message=f"Resolved export {imported_cls.__name__} is a Factory.",
        )

    if getattr(imported_cls, "__stackemic_dynamic_import__", None) is not None:
        raise _error_template(
            token,
            path=path,
            rule="no-deferred-base",
            message=(
                f"Resolved export {imported_cls.__name__} is a deferred dynamic Artefact "
                "and cannot be used as an imported base."
            ),
        )

    if not (
        hasattr(imported_cls, "get_config")
        and callable(getattr(imported_cls, "get_config"))
        and hasattr(imported_cls, "_factory_models")
    ):
        raise _error_template(
            token,
            path=path,
            rule="stack-shape",
            message=f"Resolved export {imported_cls.__name__} is not Stack-like.",
        )

    if getattr(imported_cls, "__table__", None) is not None:
        raise _error_template(
            token,
            path=path,
            rule="table-less-required",
            message=f"Resolved export {imported_cls.__name__} defines '__table__'.",
        )

    tablename = imported_cls.__dict__.get("__tablename__")
    if isinstance(tablename, str) and tablename.strip():
        raise _error_template(
            token,
            path=path,
            rule="table-less-required",
            message=f"Resolved export {imported_cls.__name__} defines '__tablename__'.",
        )

    primary_model = getattr(imported_cls, "_primary_model", None)
    if isinstance(primary_model, type) and issubclass(primary_model, BaseModel):
        primary_tablename = primary_model.__dict__.get("__tablename__")
        if isinstance(primary_tablename, str) and primary_tablename.strip():
            raise _error_template(
                token,
                path=path,
                rule="table-less-required",
                message=(
                    f"Resolved export {imported_cls.__name__} uses table-mapped primary "
                    f"model {primary_model.__name__} with __tablename__."
                ),
            )
        if getattr(primary_model, "__table__", None) is not None:
            raise _error_template(
                token,
                path=path,
                rule="table-less-required",
                message=(
                    f"Resolved export {imported_cls.__name__} uses table-mapped primary "
                    f"model {primary_model.__name__}."
                ),
            )


def _compute_artefact_selectors(
    template_cls: Type[Any],
    attrs: Dict[str, Any],
    env: Mapping[str, Any],
    loops: Tuple[LoopFrame, ...],
) -> Tuple[Dict[str, str], list[str]]:
    annotations = attrs.get("__annotations__", {})
    selectors: Dict[str, str] = {}
    row_fields: list[str] = []

    field_names = [name for name in annotations if not name.startswith("_") and name != "id"]

    innermost_alias = loops[-1].alias if loops else None

    for field_name in field_names:
        if field_name in attrs:
            selectors[field_name] = str(attrs[field_name])
            continue

        if innermost_alias and innermost_alias in env:
            try:
                value = get_attr(env[innermost_alias], field_name)
                selectors[field_name] = str(value)
                continue
            except (AttributeError, KeyError, TypeError):
                pass

        parent_matches = {}
        for frame in loops[:-1]:
            alias = frame.alias
            if alias in env:
                try:
                    value = get_attr(env[alias], field_name)
                    parent_matches[alias] = value
                except (AttributeError, KeyError, TypeError):
                    pass

        if len(parent_matches) == 1:
            selectors[field_name] = str(next(iter(parent_matches.values())))
        elif len(parent_matches) > 1:
            raise FactoryExpansionError(
                f"Ambiguous selector '{field_name}' on {template_cls.__name__} — "
                f"multiple loop items supply it ({', '.join(parent_matches)}). "
                "Set the value explicitly in the template class."
            )
        else:
            row_fields.append(field_name)

    return selectors, row_fields


def _build_generated_stack(
    template: StackTemplate,
    *,
    data: Any,
    env: Mapping[str, Any],
    factory_cls: Type[Factory],
) -> Type[Any] | None:
    template_cls = template.cls
    raw_name = template_cls.__dict__.get("__name__", template_cls.__name__)
    class_name = str(render(raw_name, data=data, env=env))
    if not class_name:
        raise FactoryExpansionError("Generated stack class name cannot be empty.")

    factory_env = {key: slug(value) for key, value in env.items()}
    scope_source = (
        f"{factory_cls.__module__}.{factory_cls.__qualname__}:"
        f"{template.name}:{class_name}:{sorted(factory_env.items())!r}"
    )
    attrs: Dict[str, Any] = {
        "__module__": template_cls.__module__,
        "__annotations__": dict(getattr(template_cls, "__annotations__", {}) or {}),
        "__stackemic_factory__": {
            "factory": factory_cls.__name__,
            "tag": getattr(factory_cls, "tag", None),
            "template": template.name,
            "env": factory_env,
        },
        "_stack_scope_id": f"stack_{hashlib.sha1(scope_source.encode()).hexdigest()[:12]}",
        "_surface_classes": [],
    }
    authored = TemplateAttributes(
        template_cls, class_name=class_name, loops=template.loops, data=data, env=env
    )
    attrs.update(authored.collect())

    base = template_cls.__bases__[0] if template_cls.__bases__ else object
    dynamic_import = getattr(template_cls, "__stackemic_dynamic_import__", None)
    if isinstance(dynamic_import, DynamicStackImport):
        if env:
            suffix = "_".join(slug(value) for value in env.values())
            if suffix and not class_name.lower().endswith(f"_{suffix.lower()}"):
                class_name = f"{class_name}_{suffix}"
        source = {
            "kind": "dynamic",
            "path": "",
            "content_hash": "",
        }
        dynamic_module_bytes: bytes = b""
        dynamic_options = getattr(template_cls, "__stackemic_dynamic_import_options__", None) or {}
        if not isinstance(dynamic_options, Mapping):
            raise FactoryExpansionError(
                f"Dynamic import metadata for {template_cls.__name__} is malformed."
            )

        rendered_path = render(
            dynamic_import.path_template,
            data=data,
            env=env,
        )
        if not isinstance(rendered_path, str):
            raise _error_template(
                template_cls,
                path=str(rendered_path),
                rule="render-path",
                message="Dynamic path did not render to a string.",
            )

        resolved_path = _resolve_dynamic_path(rendered_path, factory_cls=factory_cls)
        optional = bool(getattr(dynamic_import, "optional", False))
        try:
            dynamic_module_bytes = Path(resolved_path).read_bytes()
            imported_stack, content_hash = load_dynamic_stack(dynamic_import, resolved_path)
            source["path"] = resolved_path
            source["content_hash"] = content_hash
        except FileNotFoundError as exc:
            if optional:
                return None
            raise _error_template(
                template_cls,
                path=resolved_path,
                rule="file-exists",
                message=str(exc),
            ) from exc
        except DynamicImportSelectionError as exc:
            rule = "dynamic-import" if dynamic_import.export is not None else "export-selection"
            raise _error_template(
                template_cls,
                path=resolved_path,
                rule=rule,
                message=str(exc),
                candidates=getattr(exc, "candidates", ()),
            ) from exc
        except (TypeError, ValueError, ImportError, RuntimeError, LookupError) as exc:
            raise _error_template(
                template_cls,
                path=resolved_path,
                rule="dynamic-import",
                message=str(exc),
            ) from exc

        _validate_dynamic_base(imported_stack, path=resolved_path, token=dynamic_import)

        for name, annotation in (getattr(imported_stack, "__annotations__", {}) or {}).items():
            if name.startswith("_") or name == "id":
                continue
            attrs["__annotations__"].setdefault(name, annotation)
            if name not in attrs and name in imported_stack.__dict__:
                attrs[name] = imported_stack.__dict__[name]

        base = Artefact(
            imported_stack,
            *tuple(dynamic_options.get("items", ())),
            hotswap=bool(dynamic_options.get("hotswap", False)),
            parents=dynamic_options.get("parents", ()),
            constellations=dynamic_options.get("constellations", ()),
            plugins=dynamic_options.get("plugins", ()),
            namespace_collision_policy=dynamic_options.get("namespace_collision_policy", "error"),
        )
    else:
        source = {"kind": "template"}

    artefact_meta = getattr(template_cls, "__stackemic_artefact__", None)
    if artefact_meta is not None:
        selector_values, row_fields = _compute_artefact_selectors(
            template_cls, attrs, env, template.loops
        )
        generated_fingerprint = class_name
        for field_name in selector_values:
            if field_name not in attrs:
                attrs[field_name] = selector_values[field_name]
        attrs["__stackemic_artefact__"] = {
            **artefact_meta,
            "factory_name": factory_cls.__name__,
            "template_name": template.name,
            "generated_fingerprint": generated_fingerprint,
            "hotswap": bool(
                artefact_meta.get("hotswap", False) or getattr(factory_cls, "hotswap", False)
            ),
            "selector_values": selector_values,
            "row_fields": row_fields,
            "source": source,
        }

    generated_stack = type(class_name, (base,), attrs)
    authored.bind_class(generated_stack)
    if isinstance(dynamic_import, DynamicStackImport) and artefact_meta is not None:
        endpoint_names = [
            name
            for name, value in vars(generated_stack).items()
            if callable(value) and getattr(value, "_http_metadata", None) is not None
        ]
        canonical_shape = _canonical_enrichment_shape(
            getattr(generated_stack, "__annotations__", {}) or {},
            endpoint_names,
            str(getattr(generated_stack, "__tablename__", "")),
        )
        cast(Any, generated_stack).__stackemic_artefact__["generated_fingerprint"] = hashlib.sha256(
            dynamic_module_bytes + canonical_shape.encode()
        ).hexdigest()[:16]

    return generated_stack


@dataclass(frozen=True)
class FactoryData:
    """Data supplied in place of calling ``Factory.load()``."""

    value: Any


def load_factory_data(factory_cls: Type[Factory], ctx: Mapping[str, Any] | None) -> Any:
    factory = factory_cls()
    if inspect.signature(factory.load).parameters:
        return factory.load(ctx)
    return factory.load()


def expand_factory(
    factory_cls: Type[Factory],
    *,
    ctx: Mapping[str, Any] | None = None,
    supplied: FactoryData | None = None,
) -> FactoryExpansion:
    if not isinstance(factory_cls, type) or not issubclass(factory_cls, Factory):
        raise TypeError("expand_factory() expects a Factory subclass.")
    data = load_factory_data(factory_cls, ctx) if supplied is None else supplied.value
    templates = tuple(getattr(factory_cls, "__stackemic_factory_templates__", ()) or ())
    orbit_templates = tuple(getattr(factory_cls, "__stackemic_orbit_templates__", ()) or ())
    stacks: list[type] = []
    orbits: list[Orbit] = []
    seen_names: set[str] = set()
    seen_orbit_slugs: set[str] = set()
    for template in templates:
        for env in expand_frames(template.loops, data=data):
            stack = _build_generated_stack(template, data=data, env=env, factory_cls=factory_cls)
            if stack is None:
                continue
            if stack.__name__ in seen_names:
                raise FactoryExpansionError(
                    f"Factory generated duplicate stack '{stack.__name__}'."
                )
            seen_names.add(stack.__name__)
            stacks.append(stack)
    for template in orbit_templates:
        for env in expand_frames(template.loops, data=data):
            orbit = _build_generated_orbit(template, data=data, env=env)
            if orbit.slug in seen_orbit_slugs:
                raise FactoryExpansionError(
                    f"Factory generated duplicate Orbit slug '{orbit.slug}'."
                )
            seen_orbit_slugs.add(orbit.slug)
            orbits.append(orbit)
    if orbits and getattr(factory_cls, "hotswap", False):
        raise FactoryExpansionError(
            f"Factory '{factory_cls.__name__}' generates Orbits and cannot use hotswap=True; "
            "Orbit changes require a complete runtime rebuild."
        )
    expansion = FactoryExpansion(stacks=tuple(stacks), orbits=tuple(orbits), data=data)
    if getattr(factory_cls, "refreshable", False):
        from .refreshable import validate_refreshable_expansion

        validate_refreshable_expansion(factory_cls, expansion)
    return expansion
