from __future__ import annotations

from dataclasses import dataclass, field, replace
from typing import Any, Awaitable, Callable, Literal, Mapping

from .documentation import AdapterDocumentationContribution
from .mounts import mount_application
from .projection import AdapterProjection

AdapterOutputKind = Literal["asgi", "server", "mount", "client"]
# Issues the credential headers that act as one account of the application (``None``: the only one).
CredentialIssuer = Callable[[str | None], Mapping[str, str] | Awaitable[Mapping[str, str]]]


@dataclass(frozen=True)
class AdapterMount:
    path: str
    app: Any
    metadata: Mapping[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class AdapterRuntimeMount:
    """ASGI surface reachable only through the authenticated runtime control plane."""

    path: str
    app: Any
    metadata: Mapping[str, Any] = field(default_factory=dict)
    # A function, so not part of ``metadata``, which stays plain data.
    credential: CredentialIssuer | None = None


@dataclass(frozen=True)
class AdapterLauncher:
    kind: str
    options: Mapping[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class AdapterApplication:
    identity: str
    application_name: str
    adapter_name: str
    interface_name: str
    surface_name: str
    target: Any
    owner: Any
    lifecycle: Any
    launcher: AdapterLauncher
    projection: AdapterProjection = AdapterProjection()
    metadata: Mapping[str, Any] = field(default_factory=dict)
    published: bool = True


@dataclass(frozen=True)
class AdapterSurface:
    target: Any
    kind: AdapterOutputKind = "asgi"
    metadata: Mapping[str, Any] = field(default_factory=dict)
    launcher: AdapterLauncher | None = None


@dataclass(frozen=True)
class AdapterBuildResult:
    target: Any
    documentation: AdapterDocumentationContribution
    client_surfaces: Callable[[], tuple[Any, ...]] | None = None
    mounts: tuple[AdapterMount, ...] = ()
    runtime_mounts: tuple[AdapterRuntimeMount, ...] = ()
    runtime_exports: Mapping[str, Any] = field(default_factory=dict)
    metadata: Mapping[str, Any] = field(default_factory=dict)
    surfaces: tuple[AdapterSurface, ...] = ()
    projection: AdapterProjection = AdapterProjection()


@dataclass(frozen=True)
class AdapterOutput:
    name: str
    adapter_name: str
    kind: AdapterOutputKind
    documentation: AdapterDocumentationContribution
    target: Any
    context: Any
    is_primary: bool
    client_surfaces: Callable[[], tuple[Any, ...]] | None = None
    mounts: tuple[AdapterMount, ...] = ()
    runtime_mounts: tuple[AdapterRuntimeMount, ...] = ()
    runtime_exports: Mapping[str, Any] = field(default_factory=dict)
    metadata: Mapping[str, Any] = field(default_factory=dict)
    surfaces: tuple[AdapterSurface, ...] = ()
    projection: AdapterProjection = AdapterProjection()


def register_adapter_application(
    *,
    owner: Any,
    output_name: str,
    adapter_name: str,
    interface_name: str,
    surface_name: str,
    target: Any,
    launcher: AdapterLauncher,
    projection: AdapterProjection = AdapterProjection(),
    metadata: Mapping[str, Any] | None = None,
) -> AdapterApplication:
    """Publish one adapter-native application bound to its Stackemic owner."""

    application_name = str(getattr(owner, "name", "") or "").strip()
    if not application_name:
        raise ValueError("Adapter application owner must have a non-empty name.")
    if getattr(getattr(owner, "runtime_state", None), "lifespan_active", False):
        raise RuntimeError("Adapter applications must be registered before serving starts.")
    normalized_output = str(output_name).strip()
    normalized_adapter = str(adapter_name).strip()
    normalized_interface = str(interface_name).strip()
    normalized_surface = str(surface_name).strip()
    if not all((normalized_output, normalized_adapter, normalized_interface, normalized_surface)):
        raise ValueError("Adapter application identities must not be empty.")
    outputs = getattr(owner, "outputs", None)
    if not isinstance(outputs, dict) or normalized_output not in outputs:
        raise ValueError(
            f"Adapter output '{normalized_output}' is not registered on '{application_name}'."
        )
    output = outputs[normalized_output]
    if str(getattr(output, "adapter_name", "")) != normalized_adapter:
        raise ValueError(
            f"Adapter output '{normalized_output}' belongs to '{getattr(output, 'adapter_name', '')}', "
            f"not '{normalized_adapter}'."
        )
    identity = f"{application_name}:{normalized_interface}:{normalized_surface}"
    registry = dict(getattr(owner, "_adapter_applications", {}) or {})
    if identity in registry:
        raise ValueError(f"Adapter application '{identity}' is already registered.")
    if any(application.target is target for application in registry.values()):
        raise ValueError("Adapter native target is already registered to this application.")
    values = dict(metadata or {})
    values.update(
        {
            "application": application_name,
            "adapter": normalized_adapter,
            "interface": normalized_interface,
            "surface": normalized_surface,
        }
    )
    application = AdapterApplication(
        identity=identity,
        application_name=application_name,
        adapter_name=normalized_adapter,
        interface_name=normalized_interface,
        surface_name=normalized_surface,
        target=target,
        owner=owner,
        lifecycle=getattr(owner, "_application_lifespan_coordinator", None),
        launcher=launcher,
        projection=projection,
        metadata=values,
    )
    surface = AdapterSurface(
        target=target,
        kind=getattr(output, "kind", "server"),
        metadata=values,
        launcher=launcher,
    )
    registry[identity] = application
    outputs[normalized_output] = replace(output, surfaces=tuple((*output.surfaces, surface)))
    owner._adapter_applications = registry
    return application


def adapter_application_for_target(owner: Any, target: Any) -> AdapterApplication | None:
    """Return registered adapter application for exact native target identity."""

    return next(
        (
            application
            for application in dict(getattr(owner, "_adapter_applications", {}) or {}).values()
            if application.target is target
        ),
        None,
    )


def register_dynamic_adapter_mounts(instance: Any, mounts: Any) -> None:
    """Publish one late adapter mount through generic runtime state."""
    values = tuple(mounts)
    if not values:
        return
    normalized_paths: list[str] = []
    for mount in values:
        path = str(getattr(mount, "path", "") or "").strip()
        app = getattr(mount, "app", None)
        if not path or app is None:
            raise ValueError("Dynamic adapter mounts require non-empty path and app.")
        normalized_paths.append(path.rstrip("/") or "/")
    if len(set(normalized_paths)) != len(normalized_paths):
        raise ValueError("Dynamic adapter mount paths must be unique.")
    paths: set[str] = getattr(instance, "_adapter_dynamic_mount_paths", set())
    existing = {
        str(existing_mount.path).rstrip("/") or "/"
        for output in getattr(instance, "outputs", {}).values()
        for existing_mount in (*output.mounts, *output.runtime_mounts)
    }
    for normalized in normalized_paths:
        if normalized in existing or normalized in paths:
            raise ValueError(f"Dynamic adapter mount path '{normalized}' is already registered.")
    output = getattr(instance, "outputs", {}).get(getattr(instance, "primary_adapter_name", ""))
    target = getattr(output, "target", None) if output is not None else None
    mount_fn = getattr(target, "mount", None)
    regular = tuple(
        (mount, path)
        for mount, path in zip(values, normalized_paths)
        if not str(getattr(mount, "path", "") or "").startswith("/_stackemic/runtime/")
    )
    if regular and not callable(mount_fn):
        raise TypeError("Dynamic adapter mounts require a mountable primary ASGI adapter.")
    host_paths = {
        str(getattr(route, "path", "")).rstrip("/") or "/"
        for route in getattr(target, "routes", ())
        if str(getattr(route, "path", "") or "")
    }
    if any(path in host_paths for _mount, path in regular):
        collision = next(path for _mount, path in regular if path in host_paths)
        raise ValueError(f"Dynamic adapter mount path '{collision}' conflicts with host route.")
    for application in tuple(getattr(instance, "apps", {}).values()):
        parent = getattr(application, "mount_path", None)
        hidden = next(
            (path for _mount, path in regular if parent and f"{path}/".startswith(f"{parent}/")),
            None,
        )
        if hidden is not None:
            raise ValueError(
                f"Dynamic adapter mount path '{hidden}' is below the path of the preserved "
                f"application '{application.name}', which answers it: '{parent}'. Give the "
                "application another path: App(..., path=...)."
            )
    ids: set[int] = getattr(instance, "_adapter_mount_lifespan_ids", set())
    lifespans = getattr(instance, "_adapter_mount_lifespans", [])
    old_routes = list(getattr(target, "routes", ()) or ())
    old_paths = set(paths)
    old_ids = set(ids)
    old_lifespans = list(lifespans)
    try:
        # Longest first: a mount takes every path below it.
        for mount, normalized in sorted(
            zip(values, normalized_paths), key=lambda item: len(item[1]), reverse=True
        ):
            paths.add(normalized)
            app = getattr(mount, "app", None)
            if getattr(mount, "metadata", {}).get("own_host_policy") is True:
                instance._own_host_policy_paths.add(normalized)
            lifespan = getattr(app, "lifespan", None)
            owner = getattr(app, "lifespan_owner", app)
            if callable(lifespan) and id(owner) not in ids:
                ids.add(id(owner))
                lifespans.append((app, lifespan))
            if not str(getattr(mount, "path", "") or "").startswith("/_stackemic/runtime/"):
                mount_application(target, str(getattr(mount, "path")), app)
    except BaseException:
        paths.clear()
        paths.update(old_paths)
        ids.clear()
        ids.update(old_ids)
        lifespans[:] = old_lifespans
        routes = getattr(target, "routes", None)
        if isinstance(routes, list):
            routes[:] = old_routes
        raise


def register_dynamic_adapter_mount(instance: Any, mount: Any) -> None:
    """Publish one late adapter mount through generic runtime state."""
    register_dynamic_adapter_mounts(instance, (mount,))
