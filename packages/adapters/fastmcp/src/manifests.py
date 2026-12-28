"""FastMCP manifest normalization and validation."""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from hashlib import sha256
from pathlib import Path
from typing import Any, Mapping
from urllib.parse import urlparse


def _is_url(value: str) -> bool:
    if Path(value).expanduser().is_absolute():
        return False
    parsed = urlparse(value)
    return bool(parsed.scheme and parsed.scheme not in {"file"})


def _canonical_json(value: Any) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"))


def _require_mapping(value: Any, *, label: str) -> Mapping[str, Any]:
    if not isinstance(value, Mapping):
        raise ValueError(f"{label} must be a mapping.")
    return value


def _stable_route_id(
    manifest_name: str,
    kind: str,
    name: str,
    *,
    uri: str | None,
    input_schema: Mapping[str, Any],
    output_schema: Mapping[str, Any],
) -> str:
    payload = {
        "manifest": manifest_name,
        "kind": kind,
        "name": name,
        "uri": uri,
        "input_schema": input_schema,
        "output_schema": output_schema,
    }
    digest = sha256(_canonical_json(payload).encode("utf-8")).hexdigest()[:16]
    return f"mcp:{manifest_name}:{kind}:{name}:{digest}"


@dataclass(frozen=True, slots=True)
class MCPManifestEntry:
    manifest_name: str
    kind: str
    name: str
    input_schema: Mapping[str, Any]
    output_schema: Mapping[str, Any]
    description: str = ""
    uri: str | None = None
    route_id: str = field(init=False)

    def __post_init__(self) -> None:
        object.__setattr__(
            self,
            "route_id",
            _stable_route_id(
                manifest_name=self.manifest_name,
                kind=self.kind,
                name=self.name,
                uri=self.uri,
                input_schema=self.input_schema,
                output_schema=self.output_schema,
            ),
        )

    def to_dict(self) -> dict[str, Any]:
        result: dict[str, Any] = {
            "kind": self.kind,
            "name": self.name,
            "input_schema": dict(self.input_schema),
            "output_schema": dict(self.output_schema),
            "route_id": self.route_id,
        }
        if self.description:
            result["description"] = self.description
        if self.uri is not None:
            result["uri"] = self.uri
        return result


@dataclass(frozen=True, slots=True)
class MCPManifest:
    name: str
    tools: tuple[MCPManifestEntry, ...] = ()
    resources: tuple[MCPManifestEntry, ...] = ()
    source_path: str | None = None

    def iter_entries(self) -> tuple[MCPManifestEntry, ...]:
        return tuple(
            sorted(
                (*self.tools, *self.resources),
                key=lambda entry: (entry.kind, entry.name, entry.uri or ""),
            )
        )

    def to_dict(self) -> dict[str, Any]:
        result: dict[str, Any] = {
            "name": self.name,
            "tools": [entry.to_dict() for entry in self.tools],
            "resources": [entry.to_dict() for entry in self.resources],
        }
        if self.source_path is not None:
            result["source_path"] = self.source_path
        return result


def _load_manifest_mapping(path_or_mapping: Any) -> tuple[Mapping[str, Any], str | None]:
    if isinstance(path_or_mapping, Mapping):
        return path_or_mapping, None

    if isinstance(path_or_mapping, (str, Path)):
        value = str(path_or_mapping)
        if _is_url(value):
            raise ValueError("Network discovery is not supported for MCP manifests.")
        path = Path(value)
        if not path.exists():
            raise ValueError(f"MCP manifest path does not exist: {path}")
        return json.loads(path.read_text(encoding="utf-8")), str(path)

    raise TypeError("Manifest input must be a mapping or a filesystem path.")


def _load_entry(section: str, entry: Mapping[str, Any], *, manifest_name: str) -> MCPManifestEntry:
    kind = section[:-1] if section.endswith("s") else section
    name = entry.get("name")
    if not isinstance(name, str) or not name.strip():
        raise ValueError(f"{section} entries must define a non-empty `name`.")

    input_schema = entry.get("input_schema")
    output_schema = entry.get("output_schema")
    if not isinstance(input_schema, Mapping) or not isinstance(output_schema, Mapping):
        raise ValueError(f"{section} '{name}' must declare exact input/output schemas.")

    description = entry.get("description", "")
    if description is not None and not isinstance(description, str):
        raise ValueError(f"{section} '{name}' description must be a string.")

    uri = entry.get("uri")
    if uri is not None and not isinstance(uri, str):
        raise ValueError(f"{section} '{name}' uri must be a string when provided.")

    manifest_entry = MCPManifestEntry(
        manifest_name=manifest_name,
        kind=kind,
        name=name.strip(),
        input_schema=input_schema,
        output_schema=output_schema,
        description=description or "",
        uri=uri,
    )
    return manifest_entry


def load_mcp_manifest(path_or_mapping: Any) -> MCPManifest:
    """Load and normalize a FastMCP manifest."""

    raw_manifest, source_path = _load_manifest_mapping(path_or_mapping)
    manifest = _require_mapping(raw_manifest, label="MCP manifest")

    name = manifest.get("name")
    if not isinstance(name, str) or not name.strip():
        if source_path is None:
            raise ValueError("MCP manifest must define a non-empty `name`.")
        name = Path(source_path).stem

    tools_raw = manifest.get("tools", [])
    resources_raw = manifest.get("resources", [])
    if not isinstance(tools_raw, list):
        raise ValueError("MCP manifest `tools` must be a list.")
    if not isinstance(resources_raw, list):
        raise ValueError("MCP manifest `resources` must be a list.")

    tools = tuple(
        sorted(
            (_load_entry("tools", entry, manifest_name=name) for entry in tools_raw),
            key=lambda entry: (entry.kind, entry.name, entry.uri or ""),
        )
    )
    resources = tuple(
        sorted(
            (_load_entry("resources", entry, manifest_name=name) for entry in resources_raw),
            key=lambda entry: (entry.kind, entry.name, entry.uri or ""),
        )
    )

    return MCPManifest(name=name, tools=tools, resources=resources, source_path=source_path)
