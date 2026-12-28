from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Iterable, Mapping, Type

from stackemic.core.factories import Factory, FactoryData
from stackemic.core.stacks.orbit import Orbit
from stackemic.runtime.codegen.artifacts.catalog import ArtefactCatalog


@dataclass(frozen=True)
class ExpandedFactories:
    stacks: tuple[Type[Any], ...]
    orbits: tuple[Orbit, ...]
    manifest: tuple[dict[str, Any], ...]
    artefact_catalog: ArtefactCatalog
    data: Mapping[Type[Any], Any] = field(default_factory=dict)


def validate_no_factories_in_stacks(stacks: Iterable[Type[Any]]) -> None:
    for entry in stacks:
        if isinstance(entry, type) and issubclass(entry, Factory):
            raise TypeError(
                f"'{entry.__name__}' is a Factory and must be passed via "
                f"factories=[...], not stacks=[...]. "
                f"Use Stackemic(..., factories=[{entry.__name__}]) instead."
            )


def expand_factories(
    factories: Iterable[Type[Factory]],
    *,
    ctx: Mapping[str, Any] | None = None,
    artefact_catalog: ArtefactCatalog | None = None,
    supplied: Mapping[Type[Any], Any] | None = None,
) -> ExpandedFactories:
    expanded: list[Type[Any]] = []
    orbits: list[Orbit] = []
    manifest: list[dict[str, Any]] = []
    loaded: dict[Type[Any], Any] = {}
    catalog = artefact_catalog or ArtefactCatalog()

    for entry in factories:
        if not (isinstance(entry, type) and issubclass(entry, Factory)):
            raise TypeError(
                f"factories= expects Factory subclasses, got '{type(entry).__name__}': {entry!r}"
            )
        if supplied is not None and entry in supplied:
            expansion = entry.__stackemic_expansion__(
                ctx=ctx, supplied=FactoryData(supplied[entry])
            )
        else:
            expansion = entry.__stackemic_expansion__(ctx=ctx)
        loaded[entry] = expansion.data
        generated = expansion.stacks

        template_map = {}
        for template in getattr(entry, "__stackemic_factory_templates__", ()):
            template_map[template.name] = template.cls

        artefacts = []
        for stack in generated:
            factory_meta = getattr(stack, "__stackemic_factory__", {}) or {}
            artefact_meta = getattr(stack, "__stackemic_artefact__", {}) or {}
            template_name = factory_meta.get("template", "") or artefact_meta.get(
                "template_name", ""
            )
            if artefact_meta and template_name and template_name in template_map:
                catalog.register(template_map[template_name], stack)

            source = artefact_meta.get("source")
            if not isinstance(source, Mapping):
                source = {"kind": "template"}

            artefacts.append(
                {
                    "name": stack.__name__,
                    "table_name": getattr(stack, "__tablename__", ""),
                    "selectors": dict(artefact_meta.get("selector_values", {})),
                    "fingerprint": artefact_meta.get("generated_fingerprint", stack.__name__),
                    "hotswap": bool(
                        artefact_meta.get("hotswap", False) or getattr(entry, "hotswap", False)
                    ),
                    "dependencies": artefact_meta.get("dependencies", {}),
                    "source": source,
                }
            )

        manifest.append(
            {
                "factory": entry.__name__,
                "tag": getattr(entry, "tag", None),
                "hotswap": bool(getattr(entry, "hotswap", False)),
                "refreshable": bool(getattr(entry, "refreshable", False)),
                "artefacts": artefacts,
                "orbits": tuple(orbit.slug for orbit in expansion.orbits),
            }
        )
        expanded.extend(generated)
        orbits.extend(expansion.orbits)

    return ExpandedFactories(
        stacks=tuple(expanded),
        orbits=tuple(orbits),
        manifest=tuple(manifest),
        artefact_catalog=catalog,
        data=loaded,
    )


__all__ = ["ExpandedFactories", "expand_factories", "validate_no_factories_in_stacks"]
