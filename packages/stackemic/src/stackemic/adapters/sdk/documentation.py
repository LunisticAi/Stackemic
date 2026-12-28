"""Strict, transport-neutral adapter documentation contracts.

Adapters serialize their native public contracts explicitly. This boundary never
calls user serializers, resolves schema references, or probes a runtime.
"""

from __future__ import annotations

import json
import math
from dataclasses import dataclass
from types import MappingProxyType
from typing import (
    Any,
    Callable,
    Iterable,
    Literal,
    Mapping,
    NoReturn,
    TypeAlias,
    TypedDict,
    Union,
    cast,
)

from .exposure import AdapterRouteExposure

JSONValue: TypeAlias = Union[None, bool, int, float, str, list["JSONValue"], dict[str, "JSONValue"]]
JSONSchema: TypeAlias = Union[dict[str, JSONValue], bool]
RequirementKind: TypeAlias = Literal[
    "package", "configuration", "capability", "transport", "plugin"
]
RequirementStatus: TypeAlias = Literal["satisfied", "missing", "disabled", "unknown"]
EntityKind: TypeAlias = Literal[
    "http.operation",
    "websocket.channel",
    "mcp.tool",
    "mcp.resource",
    "mcp.resource-template",
    "mcp.prompt",
    "cli.command",
    "openapi.document",
    "webmcp.tool",
]


class PackageRequirement(TypedDict):
    distribution: str
    version_specifier: str


class Requirement(TypedDict):
    id: str
    kind: RequirementKind
    title: str
    description: str
    required: bool
    status: RequirementStatus
    evidence: str | None
    remediation: str | None
    plugin_ids: list[str]


class Transport(TypedDict):
    kind: Literal[
        "http", "websocket", "streamable-http", "sse", "stdio", "in-process", "cli", "browser"
    ]
    path: str | None
    url_template: str | None
    command_template: str | None


class Surface(TypedDict):
    id: str
    name: str
    interface: str
    description: str
    status: Literal["configured", "disabled"]
    transports: list[Transport]
    requirements: list[Requirement]
    entity_ids: list[str]


class Example(TypedDict):
    title: str
    language: str
    code: str
    placeholders: list[str]


class CliParameter(TypedDict):
    name: str
    kind: Literal["argument", "option"]
    opts: list[str]
    secondary_opts: list[str]
    required: bool
    nargs: int
    multiple: bool
    is_flag: bool
    type: str
    choices: list[JSONValue] | None
    default: JSONValue
    default_is_dynamic: bool
    help: str | None


class Entity(TypedDict):
    id: str
    surface_id: str
    route_id: str | None
    kind: EntityKind
    origin: Literal["endpoint", "infrastructure", "native-local"]
    name: str
    title: str | None
    description: str
    enabled: bool
    requirements: list[Requirement]
    input_schema: JSONSchema | None
    output_schema: JSONSchema | None
    schema_source: Literal["native", "core", "none"]
    native_contract: dict[str, JSONValue]
    examples: list[Example]


class AdapterDocument(TypedDict):
    version: Literal[1]
    output_name: str
    adapter_name: str
    title: str
    description: str
    status: Literal["configured", "unconfigured"]
    catalog_scope: Literal["managed"]
    packages: list[PackageRequirement]
    requirements: list[Requirement]
    surfaces: list[Surface]
    entities: list[Entity]


class AdapterDocumentationError(ValueError):
    """Safe boundary error: never embeds a rejected value or its representation."""

    def __init__(self, code: str, *, output_name: str, path: str, reason: str):
        self.code = code
        self.output_name = output_name
        self.path = path
        self.reason = reason
        super().__init__(f"{code} at {path}: {reason}")


def adapter_documentation_id(*parts: str) -> str:
    if any(type(part) is not str for part in parts):
        raise TypeError("Documentation identity parts must be strings.")
    return json.dumps(parts, ensure_ascii=False, separators=(",", ":"))


def snapshot_adapter_json(value: object, *, output_name: str = "", path: str = "$") -> Any:
    """Copy JSON and the SDK's frozen containers, rejecting all other values."""
    active: set[int] = set()

    def fail(at: str) -> NoReturn:
        raise AdapterDocumentationError(
            "ADAPTER_DOCUMENTATION_INVALID",
            output_name=output_name,
            path=at,
            reason="Expected finite JSON data without cycles.",
        )

    def copy(item: object, at: str) -> Any:
        if item is None or type(item) in (str, bool, int):
            return item
        if type(item) is float:
            if not math.isfinite(item):
                fail(at)
            return item
        if type(item) not in (dict, MappingProxyType, list, tuple):
            fail(at)
        if id(item) in active:
            fail(at)
        active.add(id(item))
        try:
            # The guard above admits only exact dict/MappingProxyType/list/tuple here.
            if type(item) in (dict, MappingProxyType):
                mapping = cast(Mapping[object, object], item)
                result: dict[str, Any] = {}
                for key, child in mapping.items():
                    if type(key) is not str:
                        fail(at)
                    result[key] = copy(child, f"{at}.{key}")
                return result
            sequence = cast(Iterable[object], item)
            return [copy(child, f"{at}[{i}]") for i, child in enumerate(sequence)]
        finally:
            active.remove(id(item))

    return copy(value, path)


_SCHEMA_REF_PREFIX = "#/components/schemas/"


def referenced_adapter_components(
    components: Mapping[str, object], *roots: object
) -> dict[str, Any]:
    """Copy the OpenAPI components that ``roots`` reach, keeping only referenced schemas.

    Every non-schema section is retained whole and its references are followed, so the
    result keeps each root self-contained. Missing schema targets are left unresolved.
    """
    source_schemas = components.get("schemas")
    schemas = source_schemas if isinstance(source_schemas, Mapping) else {}
    sections = {name: value for name, value in components.items() if name != "schemas"}
    kept: set[str] = set()
    pending = [*roots, *sections.values()]
    while pending:
        item = pending.pop()
        if isinstance(item, Mapping):
            ref = item.get("$ref")
            if type(ref) is str and ref.startswith(_SCHEMA_REF_PREFIX):
                token = ref[len(_SCHEMA_REF_PREFIX) :].split("/", 1)[0]
                name = token.replace("~1", "/").replace("~0", "~")
                if name in schemas and name not in kept:
                    kept.add(name)
                    pending.append(schemas[name])
            pending.extend(item.values())
        elif isinstance(item, (list, tuple)):
            pending.extend(item)
    result: dict[str, Any] = snapshot_adapter_json(sections)
    if kept:
        result["schemas"] = snapshot_adapter_json(
            {name: schemas[name] for name in schemas if name in kept}
        )
    return result


def _freeze(value: Any) -> Any:
    if isinstance(value, dict):
        return MappingProxyType({key: _freeze(child) for key, child in value.items()})
    if isinstance(value, list):
        return tuple(_freeze(child) for child in value)
    return value


@dataclass(frozen=True)
class AdapterDocumentationContext:
    artifacts: Mapping[str, object]
    openapi: Mapping[str, object]
    route_endpoint_ids: Mapping[str, str]
    runtime_origin: str | None
    plugin_applications: Mapping[str, Mapping[str, object]]

    def __post_init__(self) -> None:
        for name in ("artifacts", "openapi", "route_endpoint_ids", "plugin_applications"):
            object.__setattr__(self, name, _freeze(snapshot_adapter_json(getattr(self, name))))


@dataclass(frozen=True)
class AdapterDocumentationResult:
    document: Mapping[str, object]
    exposures: tuple[AdapterRouteExposure, ...] = ()


@dataclass(frozen=True)
class AdapterDocumentationContribution:
    project: Callable[[AdapterDocumentationContext], AdapterDocumentationResult]


class _Validator:
    def __init__(self, output_name: str, routes: Mapping[str, str], plugins: set[str]):
        self.output_name, self.routes, self.plugins = output_name, routes, plugins

    def fail(self, path: str, reason: str, code: str = "INVALID") -> None:
        raise AdapterDocumentationError(
            f"ADAPTER_DOCUMENTATION_{code}",
            output_name=self.output_name,
            path=path,
            reason=reason,
        )

    def record(self, value: Any, shape: type, path: str) -> None:
        if type(value) is not dict or set(value) != set(shape.__annotations__):
            self.fail(path, "Missing or unknown contract fields.")

    def typed(self, value: Any, types: tuple[type, ...], path: str) -> None:
        if type(value) not in types:
            self.fail(path, "Invalid JSON field type.")

    def string(self, value: Any, path: str, *, nullable: bool = False) -> None:
        self.typed(value, (str, type(None)) if nullable else (str,), path)

    def choice(self, value: Any, choices: tuple[str, ...], path: str) -> None:
        if type(value) is not str or value not in choices:
            self.fail(path, "Unsupported contract value.")

    def strings(self, value: Any, path: str, *, unique: bool = True) -> None:
        self.typed(value, (list,), path)
        for i, item in enumerate(value):
            self.string(item, f"{path}[{i}]")
        if unique and len(set(value)) != len(value):
            self.fail(path, "Duplicate reference.")

    def schema(self, value: Any, path: str) -> None:
        self.typed(value, (dict, bool, type(None)), path)

    def requirements(self, items: Any, path: str) -> None:
        self.typed(items, (list,), path)
        ids = set()
        for i, r in enumerate(items):
            p = f"{path}[{i}]"
            self.record(r, Requirement, p)
            for key in ("id", "title", "description"):
                self.string(r[key], f"{p}.{key}")
            if r["id"] in ids:
                self.fail(p, "Duplicate requirement identity.")
            ids.add(r["id"])
            self.choice(
                r["kind"], ("package", "configuration", "capability", "transport", "plugin"), p
            )
            self.choice(r["status"], ("satisfied", "missing", "disabled", "unknown"), p)
            self.typed(r["required"], (bool,), p)
            for key in ("evidence", "remediation"):
                self.string(r[key], f"{p}.{key}", nullable=True)
            self.strings(r["plugin_ids"], p)
            if set(r["plugin_ids"]) - self.plugins:
                self.fail(p, "Unknown plugin reference.", "REFERENCE")
            r["plugin_ids"].sort()
        items.sort(key=lambda item: item["id"])

    def native(self, entity: dict, path: str) -> str:
        kind, n = entity["kind"], entity["native_contract"]
        self.typed(n, (dict,), path)
        required = {
            "http.operation": ("method", "path", "operation", "components"),
            "websocket.channel": ("path", "direction", "route"),
            "mcp.tool": ("name", "inputSchema"),
            "mcp.resource": ("name", "uri"),
            "mcp.resource-template": ("name", "uriTemplate"),
            "mcp.prompt": ("name",),
            "cli.command": ("path", "help", "parameters", "output_format"),
            "openapi.document": ("document_path", "dashboard_path", "title", "target_base_url"),
            "webmcp.tool": ("name", "endpoint_id", "title", "description"),
        }[kind]
        if not set(required) <= set(n):
            self.fail(path, "Missing native contract fields.")
        if kind == "http.operation":
            for key in ("method", "path"):
                self.string(n[key], path)
            for key in ("operation", "components"):
                self.typed(n[key], (dict,), path)
            return f"{n['method']} {n['path']}"
        if kind == "websocket.channel":
            self.string(n["path"], path)
            self.choice(n["direction"], ("bidirectional",), path)
            self.typed(n["route"], (dict,), path)
            return cast(str, n["path"])
        if kind == "cli.command":
            self.strings(n["path"], path, unique=False)
            for key in ("help", "output_format"):
                self.string(n[key], path, nullable=True)
            self.typed(n["parameters"], (list,), path)
            for param in n["parameters"]:
                self.record(param, CliParameter, path)
                for key in ("name", "type"):
                    self.string(param[key], path)
                self.choice(param["kind"], ("argument", "option"), path)
                for key in ("opts", "secondary_opts"):
                    self.strings(param[key], path)
                for key in ("required", "multiple", "is_flag", "default_is_dynamic"):
                    self.typed(param[key], (bool,), path)
                self.typed(param["nargs"], (int,), path)
                self.typed(param["choices"], (list, type(None)), path)
                self.string(param["help"], path, nullable=True)
                if param["default_is_dynamic"] and param["default"] is not None:
                    self.fail(path, "Dynamic defaults must be null.")
            return adapter_documentation_id(*n["path"])
        if kind == "openapi.document":
            for key in required:
                self.string(n[key], path, nullable=key == "target_base_url")
            return cast(str, n["document_path"])
        self.string(n["name"], path)
        if kind == "mcp.tool":
            self.typed(n["inputSchema"], (dict, bool), path)
            if "outputSchema" in n:
                self.typed(n["outputSchema"], (dict, bool), path)
        if kind == "webmcp.tool":
            self.string(n["endpoint_id"], path)
            self.string(n["title"], path, nullable=True)
            self.string(n["description"], path)
            if self.routes.get(entity["route_id"]) != n["endpoint_id"]:
                self.fail(path, "Tool endpoint does not match its route.", "REFERENCE")
        if kind == "mcp.prompt" and "arguments" in n:
            self.typed(n["arguments"], (list,), path)
            for arg in n["arguments"]:
                self.typed(arg, (dict,), path)
                self.string(arg.get("name"), path)
                if "required" in arg:
                    self.typed(arg["required"], (bool,), path)
        key = {"mcp.resource": "uri", "mcp.resource-template": "uriTemplate"}.get(kind, "name")
        self.string(n[key], path)
        return cast(str, n[key])


def validate_adapter_documentation(
    document: object,
    *,
    output_name: str,
    adapter_name: str,
    route_endpoint_ids: Mapping[str, str],
    plugin_ids: Iterable[str],
) -> AdapterDocument:
    """Validate ownership and references, returning a canonical JSON snapshot."""
    d = snapshot_adapter_json(document, output_name=output_name)
    v = _Validator(output_name, route_endpoint_ids, set(plugin_ids))
    v.record(d, AdapterDocument, "$")
    if type(d["version"]) is not int or d["version"] != 1:
        v.fail("$.version", "Unsupported document version.")
    for key in ("output_name", "adapter_name", "title", "description"):
        v.string(d[key], f"$.{key}")
    if d["output_name"] != output_name or d["adapter_name"] != adapter_name:
        v.fail("$", "Document ownership differs from its output.", "OWNERSHIP")
    v.choice(d["status"], ("configured", "unconfigured"), "$.status")
    v.choice(d["catalog_scope"], ("managed",), "$.catalog_scope")
    v.typed(d["packages"], (list,), "$.packages")
    distributions = set()
    for package in d["packages"]:
        v.record(package, PackageRequirement, "$.packages")
        for value in package.values():
            v.string(value, "$.packages")
        if package["distribution"] in distributions:
            v.fail("$.packages", "Duplicate package requirement.")
        distributions.add(package["distribution"])
    d["packages"].sort(key=lambda p: p["distribution"])
    v.requirements(d["requirements"], "$.requirements")
    surfaces = {}
    v.typed(d["surfaces"], (list,), "$.surfaces")
    for i, s in enumerate(d["surfaces"]):
        path = f"$.surfaces[{i}]"
        v.record(s, Surface, path)
        for key in ("id", "name", "interface", "description"):
            v.string(s[key], f"{path}.{key}")
        if s["id"] in surfaces:
            v.fail(path, "Duplicate surface identity.", "OWNERSHIP")
        if s["id"] != adapter_documentation_id(output_name, s["name"]):
            v.fail(path, "Surface identity differs from its owner.", "OWNERSHIP")
        surfaces[s["id"]] = s
        v.choice(s["status"], ("configured", "disabled"), path)
        v.requirements(s["requirements"], f"{path}.requirements")
        v.strings(s["entity_ids"], f"{path}.entity_ids")
        s["entity_ids"].sort()
        v.typed(s["transports"], (list,), path)
        for t in s["transports"]:
            v.record(t, Transport, path)
            v.choice(
                t["kind"],
                (
                    "http",
                    "websocket",
                    "streamable-http",
                    "sse",
                    "stdio",
                    "in-process",
                    "cli",
                    "browser",
                ),
                path,
            )
            for key in ("path", "url_template", "command_template"):
                v.string(t[key], path, nullable=True)
    entities = {}
    v.typed(d["entities"], (list,), "$.entities")
    for i, e in enumerate(d["entities"]):
        path = f"$.entities[{i}]"
        v.record(e, Entity, path)
        for key in ("id", "surface_id", "name", "description"):
            v.string(e[key], f"{path}.{key}")
        for key in ("route_id", "title"):
            v.string(e[key], f"{path}.{key}", nullable=True)
        if e["id"] in entities:
            v.fail(path, "Duplicate entity identity.", "OWNERSHIP")
        entities[e["id"]] = e
        if e["surface_id"] not in surfaces:
            v.fail(path, "Unknown surface reference.", "REFERENCE")
        v.choice(
            e["kind"],
            (
                "http.operation",
                "websocket.channel",
                "mcp.tool",
                "mcp.resource",
                "mcp.resource-template",
                "mcp.prompt",
                "cli.command",
                "openapi.document",
                "webmcp.tool",
            ),
            path,
        )
        v.choice(e["origin"], ("endpoint", "infrastructure", "native-local"), path)
        if e["origin"] == "endpoint":
            if e["route_id"] is None or e["route_id"] not in route_endpoint_ids:
                v.fail(path, "Endpoint entity requires a known route.", "REFERENCE")
        elif e["route_id"] is not None:
            v.fail(path, "Non-endpoint entities cannot reference a route.", "OWNERSHIP")
        v.typed(e["enabled"], (bool,), path)
        v.requirements(e["requirements"], f"{path}.requirements")
        v.choice(e["schema_source"], ("native", "core", "none"), path)
        for key in ("input_schema", "output_schema"):
            v.schema(e[key], f"{path}.{key}")
        identity = v.native(e, f"{path}.native_contract")
        surface = surfaces[e["surface_id"]]
        if e["id"] != adapter_documentation_id(output_name, surface["name"], e["kind"], identity):
            v.fail(path, "Entity identity differs from its native owner.", "OWNERSHIP")
        v.typed(e["examples"], (list,), path)
        for example in e["examples"]:
            v.record(example, Example, path)
            for key in ("title", "language", "code"):
                v.string(example[key], path)
            v.strings(example["placeholders"], path)
            example["placeholders"].sort()
    for s in surfaces.values():
        expected = {e["id"] for e in entities.values() if e["surface_id"] == s["id"]}
        if set(s["entity_ids"]) != expected:
            v.fail("$.surfaces", "Surface entity references do not match ownership.", "REFERENCE")
    if d["status"] == "unconfigured" and (surfaces or entities):
        v.fail("$.status", "Unconfigured outputs cannot contain surfaces or entities.")
    d["surfaces"].sort(key=lambda s: s["id"])
    d["entities"].sort(key=lambda e: e["id"])
    return cast(AdapterDocument, d)


__all__ = [
    "AdapterDocument",
    "PackageRequirement",
    "Requirement",
    "RequirementKind",
    "RequirementStatus",
    "Surface",
    "Transport",
    "Entity",
    "EntityKind",
    "Example",
    "CliParameter",
    "JSONValue",
    "JSONSchema",
    "AdapterDocumentationContext",
    "AdapterDocumentationContribution",
    "AdapterDocumentationResult",
    "AdapterDocumentationError",
    "adapter_documentation_id",
    "referenced_adapter_components",
    "snapshot_adapter_json",
    "validate_adapter_documentation",
]
