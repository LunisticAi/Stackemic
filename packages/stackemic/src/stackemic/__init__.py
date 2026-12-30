"""
Stackemic - Build REST APIs from Python models.

Quick Start:
    from stackemic import Stackemic, BaseModel, Stack, GET, POST, Session

    class User(Stack(BaseModel)):
        __tablename__ = "users"
        name: str

        @GET
        def list(self):
            return Session.query(User).all()

        @POST
        def create(self, name, email):
            user = User(name=name, email=email)
            Session.add(user)
            return user

    from stackemic.databases import SQLite

    app = Stackemic(
        "myapp",
        stacks=[User],
        database=SQLite("app.db"),
        # base_model is optional and defaults to stackemic.BaseModel
    )

    # app is ASGI-callable (works directly with uvicorn)
    # app.routes is the route list
    # app.config is the merged ConfigGraph
"""

from __future__ import annotations

from pkgutil import extend_path
from typing import TYPE_CHECKING

from ._lazy_exports import lazy_exports
from .version import __version__

if TYPE_CHECKING:
    from . import errors, schema
    from .core.context.values import Ctx
    from .core.contracts.applications import App
    from .core.contracts.download import DownloadFile
    from .core.contracts.requirements import Requirement
    from .core.errors.contracts import ErrorMapper, ErrorMapping, ErrorMappings
    from .core.factories import DynamicStackImport, Factory, dynamic
    from .core.identity.tenancy import tenant_scope
    from .core.models.accumulator import AccumulatorModel
    from .core.models.base import BaseModel
    from .core.models.base import BaseModel as Model
    from .core.models.base import BaseModel as StackemicModel
    from .core.models.decorators import (
        DELETE,
        GET,
        OPTIONS,
        PATCH,
        POST,
        PUT,
        STREAM,
        TRACE,
        UPDATE,
        EndpointDoc,
        ExternalDocs,
        job,
        network,
        watch,
    )
    from .core.models.watch_targets import Folder
    from .core.session import Session
    from .core.stacks.artefact import Artefact
    from .core.stacks.constellation import Constellation, Constellation_factory
    from .core.stacks.hybrid import Hybrid
    from .core.stacks.orbit import Orbit
    from .core.stacks.stack import Stack
    from .embeddings import Embeddings
    from .files import Files
    from .mesh import Network, NetworkContribution, NodeView, Service
    from .runtime.codegen.artifacts.sync import sync
    from .runtime.http.security_headers import SecureHeaders
    from .runtime.jobs import (
        JobCancellationRequested,
        JobCheckpointConflict,
        JobCheckpointReceipt,
        JobExecutionContext,
        JobHandle,
        JobIdempotencyConflict,
        JobLeaseLost,
        JobMove,
        JobProtocolError,
        JobRuntimeState,
        JobsConfig,
        JobStatus,
    )
    from .runtime.leases import Lease, LeaseLost, LeaseRefused, LeaseUnavailable, LeaseView
    from .runtime.serve.lifecycle import RuntimeStartEvent, RuntimeStopEvent
    from .runtime.serve.live.delivery import DeliveryDeferred, DeliveryStatus
    from .runtime.serve.live.folders import FileChange, FileState, FolderWatcherEvent
    from .runtime.serve.live.watchers import WatcherOverlapError
    from .runtime.services.schema_management import (
        SchemaManagementConfig,
        SchemaValidationError,
    )
    from .runtime.stackemic import Stackemic
    from .storage import UploadFile, UploadPolicy
    from .stream import Stream
    from .vectors import Vectors
    from .websocket import (
        WEBSOCKET,
        WS,
        ConnectionManager,
        WebSocketConnection,
        WebSocketDisconnect,
        get_manager,
    )

__path__ = extend_path(__path__, __name__)

_DECORATORS = (
    "DELETE",
    "GET",
    "OPTIONS",
    "PATCH",
    "POST",
    "PUT",
    "STREAM",
    "TRACE",
    "UPDATE",
    "EndpointDoc",
    "ExternalDocs",
    "job",
    "network",
    "watch",
)
_JOBS = (
    "Cron",
    "Every",
    "JobsConfig",
    "JobCancellationRequested",
    "JobCheckpointConflict",
    "JobCheckpointReceipt",
    "JobExecutionContext",
    "JobHandle",
    "JobIdempotencyConflict",
    "JobLeaseLost",
    "JobMove",
    "JobProtocolError",
    "JobRuntimeState",
    "JobStatus",
)
_LEASES = (
    "Lease",
    "LeaseLost",
    "LeaseRefused",
    "LeaseUnavailable",
    "LeaseView",
)
_WEBSOCKET = (
    "WEBSOCKET",
    "WS",
    "ConnectionManager",
    "WebSocketConnection",
    "WebSocketDisconnect",
    "get_manager",
)

_EXPORTS = {
    "Stackemic": ".runtime.stackemic:Stackemic",
    "App": ".core.contracts.applications:App",
    "RuntimeStartEvent": ".runtime.serve.lifecycle:RuntimeStartEvent",
    "RuntimeStopEvent": ".runtime.serve.lifecycle:RuntimeStopEvent",
    "sync": ".runtime.codegen.artifacts.sync:sync",
    "schema": ".schema",
    "errors": ".errors",
    "BaseModel": ".core.models.base:BaseModel",
    "StackemicModel": ".core.models.base:BaseModel",
    "Model": ".core.models.base:BaseModel",
    "AccumulatorModel": ".core.models.accumulator:AccumulatorModel",
    "Factory": ".core.factories:Factory",
    "DynamicStackImport": ".core.factories:DynamicStackImport",
    "dynamic": ".core.factories:dynamic",
    "Ctx": ".core.context.values:Ctx",
    "Orbit": ".core.stacks.orbit:Orbit",
    "Requirement": ".core.contracts.requirements:Requirement",
    "Stack": ".core.stacks.stack:Stack",
    "request_transport": ".transport.request:request_transport",
    "runtime_profile": ".runtime.application_service.paths:runtime_profile",
    "Session": ".core.session:Session",
    "tenant_scope": ".core.identity.tenancy:tenant_scope",
    "ErrorMapping": ".core.errors.contracts:ErrorMapping",
    "ErrorMappings": ".core.errors.contracts:ErrorMappings",
    "ErrorMapper": ".core.errors.contracts:ErrorMapper",
    "SchemaManagementConfig": ".runtime.services.schema_management:SchemaManagementConfig",
    "SchemaValidationError": ".runtime.services.schema_management:SchemaValidationError",
    "SecureHeaders": ".runtime.http.security_headers:SecureHeaders",
    "Files": ".files:Files",
    "Folder": ".core.models.watch_targets:Folder",
    "FileChange": ".runtime.serve.live.folders:FileChange",
    "FileState": ".runtime.serve.live.folders:FileState",
    "FolderWatcherEvent": ".runtime.serve.live.folders:FolderWatcherEvent",
    "DeliveryDeferred": ".runtime.serve.live.delivery:DeliveryDeferred",
    "DeliveryStatus": ".runtime.serve.live.delivery:DeliveryStatus",
    "WatcherOverlapError": ".runtime.serve.live.watchers:WatcherOverlapError",
    "Network": ".mesh:Network",
    "NetworkContribution": ".mesh:NetworkContribution",
    "NodeView": ".mesh:NodeView",
    "Service": ".mesh:Service",
    **{name: f".core.models.decorators:{name}" for name in _DECORATORS},
    **{name: f".runtime.jobs:{name}" for name in _JOBS},
    **{name: f".runtime.leases:{name}" for name in _LEASES},
    **{name: f".websocket:{name}" for name in _WEBSOCKET},
    "Stream": ".stream:Stream",
    "Constellation": ".core.stacks.constellation:Constellation",
    "Constellation_factory": ".core.stacks.constellation:Constellation_factory",
    "Hybrid": ".core.stacks.hybrid:Hybrid",
    "Artefact": ".core.stacks.artefact:Artefact",
    "DownloadFile": ".core.contracts.download:DownloadFile",
    "UploadFile": ".storage:UploadFile",
    "UploadPolicy": ".storage:UploadPolicy",
    "Vectors": ".vectors:Vectors",
    "Embeddings": ".embeddings:Embeddings",
}

__all__ = [
    # Primary DX
    "Stackemic",
    "App",
    "RuntimeStartEvent",
    "RuntimeStopEvent",
    "sync",
    "__version__",
    "schema",
    "errors",
    # Core
    "BaseModel",
    "AccumulatorModel",
    "Factory",
    "DynamicStackImport",
    "dynamic",
    "StackemicModel",
    "Model",
    "Ctx",
    "Orbit",
    "Requirement",
    "Stack",
    "Session",
    "request_transport",
    "runtime_profile",
    "tenant_scope",
    "ErrorMapping",
    "ErrorMappings",
    "ErrorMapper",
    "SchemaManagementConfig",
    "SchemaValidationError",
    "SecureHeaders",
    "Files",
    "Network",
    "NetworkContribution",
    "NodeView",
    "Service",
    "JobsConfig",
    "JobCancellationRequested",
    "JobCheckpointConflict",
    "JobCheckpointReceipt",
    "JobExecutionContext",
    "JobHandle",
    "JobIdempotencyConflict",
    "JobLeaseLost",
    "JobMove",
    "JobProtocolError",
    "JobRuntimeState",
    "JobStatus",
    # Decorators
    "GET",
    "POST",
    "PATCH",
    "PUT",
    "DELETE",
    "OPTIONS",
    "STREAM",
    "TRACE",
    "UPDATE",
    "job",
    "network",
    "watch",
    "EndpointDoc",
    "ExternalDocs",
    "Folder",
    "FileChange",
    "FileState",
    "FolderWatcherEvent",
    "DeliveryDeferred",
    "DeliveryStatus",
    "WatcherOverlapError",
    # Leases
    "Lease",
    "LeaseLost",
    "LeaseRefused",
    "LeaseUnavailable",
    "LeaseView",
    # Stream
    "Stream",
    # WebSocket
    "WEBSOCKET",
    "WS",
    "WebSocketConnection",
    "WebSocketDisconnect",
    "ConnectionManager",
    "get_manager",
    # Stacks
    "Constellation",
    "Constellation_factory",
    "Hybrid",
    "Artefact",
    # Storage
    "DownloadFile",
    "UploadFile",
    "UploadPolicy",
    # Vectors
    "Vectors",
    "Embeddings",
]

__getattr__, __dir__ = lazy_exports(__name__, _EXPORTS)
