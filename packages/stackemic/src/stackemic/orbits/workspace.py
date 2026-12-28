"""Orbit that gives each request a client for one workspace."""

from __future__ import annotations

import functools
import os
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, ClassVar

from stackemic.core.contracts.requirements import Requirement
from stackemic.core.errors import NotFoundError, ValidationError
from stackemic.core.stacks.orbit import Orbit

from .clients import OrbitClient
from .paths import WorkspaceRoot

_RESERVED_NAMES = frozenset(name for name in dir(dict) if not name.startswith("_")) | {"at"}


@dataclass(frozen=True)
class OrbitRequest:
    """The request that a ``workspace=`` function reads. It has one form on every transport."""

    app: Any
    route: Any
    payload: Any
    """The validated input of the endpoint."""
    ctx: Mapping[str, Any] = field(default_factory=dict)
    """The values that the transport adds to ``self.ctx``."""
    transport: Any = None
    """The request object of the transport, such as the HTTP request. It can be ``None``."""


WorkspaceSource = str | os.PathLike[str] | Callable[[OrbitRequest], str | os.PathLike[str]]


class WorkspaceOrbit(Orbit):
    """Base of an Orbit whose methods work in one folder.

    The methods of ``client_type`` are directly on ``self.ctx.orbits.<slug>``. The client is
    made at the first call in a request, so a request that does not use the Orbit never
    resolves a workspace.
    """

    client_type: ClassVar[type[OrbitClient[Any]]]

    def __init__(
        self,
        slug: str,
        *,
        workspace: WorkspaceSource | None = None,
        stacks: Iterable[type[Any]] = (),
        plugins: Iterable[Any] = (),
        requirements: Iterable[Requirement] = (),
        metadata: Mapping[str, Any] | None = None,
    ) -> None:
        names = client_names(self.client_type)
        reserved = sorted(_RESERVED_NAMES.intersection(names))
        if reserved:
            raise TypeError(
                f"{self.client_type.__name__} cannot publish {', '.join(reserved)}: "
                "the Orbit context owns these names."
            )
        object.__setattr__(self, "workspace", workspace)
        super().__init__(
            slug,
            stacks=tuple(stacks),
            plugins=tuple(plugins),
            requirements=tuple(requirements),
            ctx=functools.partial(_render, self, names),
            metadata=metadata or {},
        )

    def client(self, root: Path, app: Any = None) -> OrbitClient[Any]:
        """Return the client for ``root``. ``app`` is the application that serves the request."""
        raise NotImplementedError

    def workspace_root(self, request: OrbitRequest) -> Path:
        """Return the folder of one request, or raise when it does not exist."""
        source = getattr(self, "workspace")
        if source is None:
            source = request.app.project_root
        elif callable(source):
            source = source(request)
        if source is None:
            raise ValidationError(
                f"The workspace function of Orbit '{self.slug}' returned no path.",
                code="workspace_required",
            )
        return self.existing_folder(source)

    def existing_folder(self, folder: str | os.PathLike[str]) -> Path:
        """Return the resolved folder, or raise when it is not a folder."""
        root = WorkspaceRoot(Path(folder)).path
        if not root.is_dir():
            raise NotFoundError(
                f"The workspace of Orbit '{self.slug}' is not a folder.",
                code="workspace_not_found",
            )
        return root


def client_names(client_type: type[OrbitClient[Any]]) -> tuple[str, ...]:
    """The public methods of a client class."""
    return tuple(
        name
        for name in dir(client_type)
        if not name.startswith("_") and callable(getattr(client_type, name))
    )


class _RequestClient:
    """Makes the client at the first use in one request."""

    def __init__(self, orbit: WorkspaceOrbit, request: OrbitRequest) -> None:
        self._orbit = orbit
        self._request = request

    @functools.cached_property
    def root(self) -> Path:
        return self._orbit.workspace_root(self._request)

    @functools.cached_property
    def value(self) -> OrbitClient[Any]:
        return self._orbit.client(self.root, self._request.app)

    def at(self, folder: str | os.PathLike[str]) -> OrbitClient[Any]:
        """The client of the Orbit for another folder. A relative one starts at the workspace."""
        path = Path(folder)
        if not path.is_absolute():
            path = self.root / path
        return self._orbit.client(self._orbit.existing_folder(path), self._request.app)

    def call(self, name: str, /, *args: Any, **kwargs: Any) -> Any:
        return getattr(self.value, name)(*args, **kwargs)


class _RequestSync:
    """``ctx.orbits.<slug>.sync``: the synchronous client of the request."""

    def __init__(self, client: _RequestClient) -> None:
        self._client = client

    def __getattr__(self, name: str) -> Any:
        if name.startswith("_"):
            raise AttributeError(name)
        return getattr(self._client.value.sync, name)


def _render(
    orbit: WorkspaceOrbit,
    names: tuple[str, ...],
    *,
    app: Any,
    route: Any,
    payload: Any,
    request: Any,
    request_ctx: Any,
) -> dict[str, Any]:
    client = _RequestClient(
        orbit,
        OrbitRequest(
            app=app, route=route, payload=payload, ctx=request_ctx or {}, transport=request
        ),
    )
    return {
        **{name: functools.partial(client.call, name) for name in names},
        "sync": _RequestSync(client),
        "at": client.at,
    }


__all__ = ["OrbitRequest", "WorkspaceOrbit", "WorkspaceSource", "client_names"]
