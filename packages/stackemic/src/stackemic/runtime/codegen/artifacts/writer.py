from __future__ import annotations

import json
import logging
import os
import time
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from stackemic.plugins.sdk.client_surfaces import (
    ClientSurfaceContribution,
    ClientSurfaceSelect,
    endpoint_id_for_route,
)
from stackemic.runtime.codegen.catalog.cache import (
    cache_project_json_by_key,
    get_project_cache_dir_by_key,
)
from stackemic.runtime.codegen.catalog.runtime_registry import set_runtime_artifact_signal

from .client_generation.artifacts_contract import assert_strict_artifact_v3, compute_artifact_etag
from .client_generation.client_projection import project_client_artifact
from .client_generation.export.write import write_projected_artifact
from .client_generation.generator import ClientGenerationOptions, generate_typescript

logger = logging.getLogger(__name__)


def _join_mount_path(parent: str, child: str) -> str:
    return f"/{'/'.join(part.strip('/') for part in (parent, child) if part.strip('/'))}"


def _with_rebased_etag(payload: dict[str, Any]) -> dict[str, Any]:
    payload["etag"] = compute_artifact_etag(payload)
    return payload


def _rebase_preserved_artifact(payload: dict[str, Any], mount_path: str) -> dict[str, Any]:
    rebased = json.loads(json.dumps(payload))
    rebased["base_url"] = mount_path
    applications = rebased.get("applications")
    if not isinstance(applications, dict):
        raise RuntimeError("Preserved application artifacts have no applications registry.")
    for name, raw_record in applications.items():
        if not isinstance(raw_record, dict):
            raise RuntimeError(f"Application artifact '{name}' has an invalid registry entry.")
        if raw_record.get("mode") != "preserve":
            continue
        local_mount = raw_record.get("mount_path")
        nested_artifacts = raw_record.get("artifacts")
        if not isinstance(local_mount, str) or not isinstance(nested_artifacts, dict):
            raise RuntimeError(f"Preserved application artifact '{name}' is incomplete.")
        external_mount = _join_mount_path(mount_path, local_mount)
        raw_record["mount_path"] = external_mount
        raw_record["artifacts"] = _rebase_preserved_artifact(
            nested_artifacts,
            external_mount,
        )
    return _with_rebased_etag(rebased)


def _build_client_applications(
    runtime_instance: Any | None,
    *,
    root_project_key: str,
) -> dict[str, Any]:
    if runtime_instance is None:
        return {}
    applications: dict[str, Any] = {}
    for name, handle in getattr(runtime_instance, "apps", {}).items():
        record: dict[str, Any] = {
            "mode": handle.mode,
            "mount_path": handle.mount_path,
            "project_key": handle.project_key,
            "source_project_key": handle.source_project_key,
        }
        if handle.mode == "merge":
            record["project_key"] = root_project_key
        else:
            child_path = (
                get_project_cache_dir_by_key(handle.project_key) / "stackemic.artifacts.json"
            )
            if not child_path.is_file():
                raise RuntimeError(
                    f"Preserved application '{name}' has no synchronized client artifacts."
                )
            child_payload = json.loads(child_path.read_text(encoding="utf-8"))
            if not isinstance(child_payload, dict):
                raise RuntimeError(f"Preserved application '{name}' has invalid client artifacts.")
            record["artifacts"] = _rebase_preserved_artifact(
                child_payload,
                str(handle.mount_path or ""),
            )
        applications[str(name)] = record
    return applications


def _write_client_artifacts(
    project_key: str,
    artifacts_path: Path,
    runtime_instance: Any | None,
    project_root: Path,
    *,
    surface_selectors: Mapping[str, ClientSurfaceSelect],
) -> None:
    """Write one projected artifact for each named client and the ``clients`` index."""
    full = json.loads(artifacts_path.read_text(encoding="utf-8"))
    cache_dir = artifacts_path.parent
    clients_dir = cache_dir / "clients"
    default_name = str(getattr(runtime_instance, "name", "") or project_key)
    output = getattr(runtime_instance, "outputs", {}).get("clients")
    definitions = tuple(output.target.definitions()) if output is not None else ()
    routes = {
        str(route.id): route
        for route in getattr(getattr(runtime_instance, "config", None), "iter_routes", lambda: ())()
    }
    entries: dict[str, str] = {default_name: artifacts_path.name}
    written: set[str] = set()
    for definition in definitions:
        endpoint_ids: set[str] = set()
        overrides: dict[str, Any] = {}
        for route_id in definition.route_ids:
            endpoint_id = endpoint_id_for_route(routes[route_id], full["endpoints"])
            if endpoint_id is None:
                raise RuntimeError(
                    f"Client {definition.name!r} route {route_id!r} has no client endpoint."
                )
            endpoint_ids.add(endpoint_id)
            if route_id in definition.overrides:
                overrides[endpoint_id] = definition.overrides[route_id]
        projected = project_client_artifact(
            full, frozenset(endpoint_ids), overrides, surface_selectors
        )
        assert_strict_artifact_v3({**projected, "generated_at": ""})
        relative = f"clients/{definition.name}.artifacts.json"
        write_projected_artifact(cache_dir / relative, projected)
        written.add(f"{definition.name}.artifacts.json")
        entries[definition.name] = relative
    if clients_dir.is_dir():
        for stale in clients_dir.glob("*.artifacts.json"):
            if stale.name not in written:
                stale.unlink()
    cache_project_json_by_key(
        project_key,
        "clients",
        {"version": 1, "default": default_name, "clients": entries},
        source="runtime",
        project_root=project_root,
    )


def write_artifacts(
    project_key: str,
    model_catalog: dict[str, Any],
    router: dict[str, Any],
    openapi: dict[str, Any],
    summary: dict[str, Any],
    project_root: Path,
    runtime_instance: Any | None = None,
    *,
    client_surface_contributions: tuple[ClientSurfaceContribution, ...] = (),
    client_surface_routes: tuple[Any, ...] = (),
) -> None:
    out_dir = get_project_cache_dir_by_key(project_key)

    cache_project_json_by_key(
        project_key,
        "models",
        model_catalog,
        source="runtime",
        project_root=project_root,
        summary={"model_count": len(model_catalog)},
    )
    cache_project_json_by_key(
        project_key,
        "router",
        router,
        source="runtime",
        project_root=project_root,
    )
    cache_project_json_by_key(
        project_key,
        "openapi",
        openapi,
        source="runtime",
        project_root=project_root,
    )

    options = ClientGenerationOptions(
        base_url=router.get("base_url", ""),
        emit_openapi_json=False,
        emit_router_json=False,
        strict=True,
    )
    if runtime_instance is not None:
        plugin_manager = getattr(runtime_instance, "_plugin_manager", None)
        surface_collector = getattr(plugin_manager, "client_surfaces", None)
        if not client_surface_contributions and callable(surface_collector):
            client_surface_contributions = tuple(surface_collector())
        for output in getattr(runtime_instance, "outputs", {}).values():
            provider = getattr(output, "client_surfaces", None)
            if callable(provider):
                client_surface_contributions += tuple(provider())
        if not client_surface_routes:
            iter_routes = getattr(getattr(runtime_instance, "config", None), "iter_routes", None)
            if callable(iter_routes):
                client_surface_routes = tuple(iter_routes())
    peer_routes: tuple[tuple[str, str, str, str], ...] = ()
    network = getattr(runtime_instance, "network", None)
    expose = getattr(getattr(network, "config", None), "expose", ())
    if expose:
        from stackemic.runtime.network.rpc import build_exposed

        peer_routes = tuple(
            (route_id, entry.kind, str(entry.route.http_method).upper(), str(entry.route.path))
            for route_id, entry in build_exposed(runtime_instance, expose).items()
        )
    generated = generate_typescript(
        {
            "application": {
                "id": project_key,
                "root": str(project_root.resolve()),
            },
            "applications": _build_client_applications(
                runtime_instance,
                root_project_key=project_key,
            ),
            "base_url": router.get("base_url", ""),
        },
        openapi=openapi,
        router=router,
        model_catalog=model_catalog,
        stack_catalog=summary,
        output_dir=out_dir,
        options=options,
        client_surface_contributions=client_surface_contributions,
        client_surface_routes=client_surface_routes,
        peer_routes=peer_routes,
    )

    art_path = generated.get("artifacts")
    if isinstance(art_path, str):
        artifacts_path = Path(art_path)
        _write_client_artifacts(
            project_key,
            artifacts_path,
            runtime_instance,
            project_root,
            surface_selectors={
                contribution.name: contribution.select
                for contribution in client_surface_contributions
                if contribution.select is not None
            },
        )
        if runtime_instance is not None:
            from stackemic.runtime.devtools.devtools_view_cache import (
                compile_devtools_view,
                compute_devtools_etag,
                validate_devtools_view_v5,
            )

            strict_artifacts = json.loads(artifacts_path.read_text(encoding="utf-8"))
            from stackemic.runtime.devtools.adapter_documentation import (
                materialize_adapter_documentation,
            )
            from stackemic.runtime.devtools.topology import build_runtime_topology

            documents, exposures, plugins = materialize_adapter_documentation(
                runtime_instance,
                artifacts=strict_artifacts,
                openapi=openapi,
                runtime_origin=getattr(runtime_instance, "runtime_origin", None),
            )
            topology = build_runtime_topology(
                runtime_instance,
                adapter_documents=documents,
                additional_exposures=exposures,
                plugin_applications=plugins,
            )
            devtools_graph = compile_devtools_view(strict_artifacts, topology)
            config = getattr(runtime_instance, "config", None)
            to_dict = getattr(config, "to_dict", None)
            if not callable(to_dict):
                raise RuntimeError("Runtime instance has no serializable configuration graph.")
            devtools_graph["app_graph"] = to_dict()
            validate_devtools_view_v5(devtools_graph)
            cache_project_json_by_key(
                project_key,
                "runtime_topology",
                topology,
                source="runtime",
                project_root=project_root,
                summary={
                    "adapter_count": len(topology["adapters"]),
                    "plugin_count": len(topology["plugins"]),
                    "stack_count": len(topology["stacks"]),
                    "endpoint_count": len(topology["endpoint_exposure"]),
                },
            )
            cache_project_json_by_key(
                project_key,
                "devtools_view",
                devtools_graph,
                source="runtime",
                project_root=project_root,
                summary={
                    "endpoint_count": len(devtools_graph.get("endpoints", {})),
                    "model_count": len(devtools_graph.get("models", {})),
                    "stack_count": len(devtools_graph.get("stacks", {})),
                },
            )
            set_runtime_artifact_signal(
                project_key=project_key,
                pid=os.getpid(),
                artifacts_etag=compute_devtools_etag(devtools_graph),
                artifacts_updated_at=devtools_graph.get("generated_at"),
            )
        else:
            _sync_runtime_registry_artifact_signal(project_key, artifacts_path)

    cache_project_json_by_key(
        project_key,
        "client",
        generated,
        source="runtime",
        project_root=project_root,
        summary={
            "artifacts": generated.get("artifacts"),
            "output_dir": generated.get("output_dir"),
            "endpoint_count": generated.get("endpoint_count"),
            "models": generated.get("models"),
            "base_url": generated.get("base_url"),
            "generated_at": time.time(),
        },
    )


def _sync_runtime_registry_artifact_signal(project_key: str, artifacts_path: Path) -> None:
    try:
        payload = json.loads(artifacts_path.read_text(encoding="utf-8"))
    except (OSError, ValueError, TypeError):
        return
    if not isinstance(payload, dict):
        return
    etag = payload.get("etag")
    generated_at = payload.get("generated_at")
    try:
        set_runtime_artifact_signal(
            project_key=project_key,
            pid=os.getpid(),
            artifacts_etag=str(etag) if isinstance(etag, str) else None,
            artifacts_updated_at=str(generated_at) if isinstance(generated_at, str) else None,
        )
    except Exception:
        logger.debug("registry artifact signal sync failed", exc_info=True)


__all__ = ["write_artifacts"]
