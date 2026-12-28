"""The `peer_routes` entry of the client artifacts: the exposed routes that a light member calls."""

from __future__ import annotations

from typing import Any, Dict

from .export.endpoints import canonical_route


def project_peer_routes(
    peer_routes: tuple[tuple[str, str, str, str], ...],
    endpoints: Dict[str, Dict[str, Any]],
    base_url: str,
) -> dict[str, dict[str, str]]:
    """Name the artifact endpoint of each route that the network exposes to light members."""

    prefix = canonical_route(base_url).rstrip("/") if base_url else ""
    projected: dict[str, dict[str, str]] = {}
    for route_id, kind, method, path in peer_routes:
        route_path = canonical_route(path)
        if prefix and not route_path.startswith(prefix):
            route_path = canonical_route(f"{prefix}{route_path}")
        wanted = "WEBSOCKET" if kind == "websocket" else method
        for endpoint_id, endpoint in endpoints.items():
            if (
                str(endpoint.get("method") or "").upper() == wanted
                and canonical_route(endpoint.get("path")) == route_path
            ):
                projected[route_id] = {"kind": kind, "endpoint_id": endpoint_id}
                break
        else:
            raise ValueError(f"peer route {route_id} has no artifact endpoint")
    return projected


__all__ = ["project_peer_routes"]
