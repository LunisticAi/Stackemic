from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, Optional

from stackemic.plugins.sdk.client_surfaces import ClientSurfaceContribution

from .schema_export import ClientGenerationOptions as SchemaClientGenerationOptions
from .schema_export import generate_client_artifacts


@dataclass
class ClientGenerationOptions:
    base_url: str = ""
    emit_openapi_json: bool = False
    emit_router_json: bool = False
    strict: bool = False  # refuse to write an artifact that breaks the client contract


def generate_typescript(
    manifest: Dict[str, Any],
    *,
    openapi: Optional[Dict[str, Any]],
    router: Optional[Dict[str, Any]],
    model_catalog: Dict[str, Any],
    stack_catalog: Optional[Dict[str, Any]] = None,
    output_dir: Path,
    options: ClientGenerationOptions,
    client_surface_contributions: tuple[ClientSurfaceContribution, ...] = (),
    client_surface_routes: tuple[Any, ...] = (),
    peer_routes: tuple[tuple[str, str, str, str], ...] = (),
) -> Dict[str, Any]:
    schema_options = SchemaClientGenerationOptions(
        base_url=options.base_url,
        emit_openapi_json=options.emit_openapi_json,
        emit_router_json=options.emit_router_json,
        strict=options.strict,
    )
    return generate_client_artifacts(
        manifest=manifest,
        openapi=openapi,
        router=router,
        model_catalog=model_catalog,
        stack_catalog=stack_catalog,
        output_dir=output_dir,
        options=schema_options,
        client_surface_contributions=client_surface_contributions,
        client_surface_routes=client_surface_routes,
        peer_routes=peer_routes,
    )
