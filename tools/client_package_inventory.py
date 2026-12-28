from __future__ import annotations

import json
import tomllib
from dataclasses import dataclass
from pathlib import Path
from typing import Any


@dataclass(frozen=True)
class LinkedClientPackage:
    owner_manifest: Path
    package_root: Path
    name: str
    version: str


# Keep discovery scoped to maintained Python package roots. Do not search
# generated, vendored, or nested dependency directories for pyproject.toml.
CLIENT_PACKAGE_OWNER_PATTERNS = (
    "packages/adapters/*/pyproject.toml",
    "packages/distributions/*/pyproject.toml",
    "packages/plugins/*/pyproject.toml",
    "packages/stackemic/pyproject.toml",
    "packages/tooling/*/pyproject.toml",
)


def _extension_config(data: dict[str, Any]) -> dict[str, Any] | None:
    tool = data.get("tool")
    if not isinstance(tool, dict):
        return None
    stackemic = tool.get("stackemic")
    if not isinstance(stackemic, dict):
        return None
    extension = stackemic.get("extension")
    return extension if isinstance(extension, dict) else None


def discover_linked_client_packages(root: Path) -> tuple[LinkedClientPackage, ...]:
    root = root.resolve()
    discovered: list[LinkedClientPackage] = []
    seen_names: set[str] = set()
    seen_paths: set[Path] = set()
    manifests = {
        manifest.resolve()
        for pattern in CLIENT_PACKAGE_OWNER_PATTERNS
        for manifest in root.glob(pattern)
        if manifest.is_file()
    }
    for manifest in sorted(manifests):
        owner_root = manifest.parent.resolve()
        with manifest.open("rb") as handle:
            data = tomllib.load(handle)
        extension = _extension_config(data)
        if extension is None:
            continue
        client_packages = extension.get("client-packages", [])
        if not isinstance(client_packages, list) or any(
            not isinstance(value, str) or not value.strip() for value in client_packages
        ):
            raise ValueError(f"{manifest}: tool.stackemic.extension.client-packages must be a list")
        for relative in client_packages:
            relative_path = Path(relative)
            if relative_path.is_absolute():
                raise ValueError(f"{manifest}: linked client package path must be relative")
            package_root = (owner_root / relative_path).resolve()
            try:
                package_root.relative_to(owner_root)
            except ValueError as exc:
                raise ValueError(f"{manifest}: linked client package escapes its owner") from exc
            package_json_path = package_root / "package.json"
            if not package_json_path.is_file():
                raise ValueError(
                    f"{manifest}: linked client package is missing {package_json_path}"
                )
            package = json.loads(package_json_path.read_text(encoding="utf-8"))
            name = str(package.get("name", "")).strip()
            version = str(package.get("version", "")).strip()
            if not name or not version:
                raise ValueError(f"{package_json_path}: name and version are required")
            if name in seen_names:
                raise ValueError(f"duplicate linked client package name: {name}")
            if package_root in seen_paths:
                raise ValueError(f"duplicate linked client package path: {package_root}")
            seen_names.add(name)
            seen_paths.add(package_root)
            discovered.append(
                LinkedClientPackage(
                    owner_manifest=manifest,
                    package_root=package_root,
                    name=name,
                    version=version,
                )
            )
    return tuple(discovered)
