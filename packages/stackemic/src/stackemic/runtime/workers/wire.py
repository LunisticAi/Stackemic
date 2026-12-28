"""Encode the values that cross between the main process and a worker.

Both processes load the same application, so a class of the application crosses
as its key and each side uses its own class. That covers the classes that a
Factory generates, which no import can name.
"""

from __future__ import annotations

import asyncio
import inspect
import io
import pickle
from collections import Counter
from collections.abc import Mapping
from dataclasses import dataclass, field
from types import SimpleNamespace
from typing import Any, NoReturn

from stackemic.core.errors import (
    StackemicError,
    UnavailableInWorkerError,
    WorkerTransferError,
)
from stackemic.core.execution.contracts import ExecutionRequest, TransportInputError
from stackemic.core.stacks.identity import stack_classes
from stackemic.storage.upload import UploadFile
from stackemic.transport.headers import CaseInsensitiveHeaders

_PROTOCOL = 5


def _graph_classes(application: Any) -> dict[tuple[Any, ...], type]:
    """Key every class of the stacks; equal applications give equal keys."""

    application_names = getattr(application, "_stack_application_names", None) or {}
    classes: dict[tuple[Any, ...], type] = {}
    seen: set[type] = set()
    counts: Counter[tuple[Any, ...]] = Counter()
    for stack in getattr(application, "_stacks", ()):
        primary = getattr(stack, "get_primary_basemodel", lambda: None)()
        for cls in (*stack_classes(stack), primary):
            if not isinstance(cls, type) or cls in seen:
                continue
            seen.add(cls)
            key = (
                application_names.get(stack),
                cls.__module__,
                cls.__qualname__,
                cls.__name__,
                getattr(cls, "_stack_scope_id", None),
            )
            counts[key] += 1
            classes[(*key, counts[key])] = cls
    return classes


def _unreachable(*_args: Any) -> Any:
    raise AssertionError("WorkerCodec resolves this reference itself.")


def _graph_class(key: tuple[Any, ...]) -> Any:
    return _unreachable(key)


def _remote_object(
    object_id: int,
    methods: tuple[str, ...],
    async_methods: tuple[str, ...],
    attributes: Mapping[str, Any],
) -> Any:
    return _unreachable(object_id, methods, async_methods, attributes)


def _local_object(object_id: int) -> Any:
    return _unreachable(object_id)


def _error(cls: type[StackemicError], args: tuple[Any, ...]) -> StackemicError:
    error = cls.__new__(cls)
    error.args = args
    return error


def _upload(
    filename: str, content_type: str, content: bytes, size: int | None, headers: dict[str, str]
) -> UploadFile:
    return UploadFile(
        filename=filename,
        content_type=content_type,
        file=io.BytesIO(content),
        size=size,
        headers=headers,
    )


class RemoteObject:
    """An object of the main process, used from a worker through the line.

    Its class names the methods that cross in ``__stackemic_worker_methods__``
    and the attributes to copy in ``__stackemic_worker_attributes__``.
    """

    def __init__(
        self,
        codec: WorkerCodec,
        object_id: int,
        methods: tuple[str, ...],
        async_methods: tuple[str, ...],
        attributes: Mapping[str, Any],
    ) -> None:
        self._codec = codec
        self._object_id = object_id
        self._methods = methods
        self._async_methods = async_methods
        self.__dict__.update(attributes)

    def __getattr__(self, name: str) -> Any:
        if name.startswith("_") or name not in self.__dict__.get("_methods", ()):
            raise AttributeError(name)

        def request(*args: Any, **kwargs: Any) -> Any:
            return self._codec.line.request("object.call", self._object_id, name, args, kwargs)

        if name in self._async_methods:

            async def call_async(*args: Any, **kwargs: Any) -> Any:
                return await asyncio.wrap_future(request(*args, **kwargs))

            return call_async
        return lambda *args, **kwargs: request(*args, **kwargs).result()


class _Pickler(pickle.Pickler):
    def __init__(self, buffer: io.BytesIO, codec: WorkerCodec) -> None:
        super().__init__(buffer, protocol=_PROTOCOL)
        self._codec = codec

    def reducer_override(self, obj: Any) -> Any:
        if isinstance(obj, type):
            key = self._codec._keys.get(obj)
            return NotImplemented if key is None else (_graph_class, (key,))
        if isinstance(obj, TransportInputError):
            return (
                TransportInputError,
                (obj.status, obj.code, obj.message, obj.headers, obj.details),
            )
        if isinstance(obj, RemoteObject):
            return (_local_object, (obj._object_id,))
        if isinstance(obj, StackemicError):
            return (_error, (type(obj), obj.args), dict(obj.__dict__))
        if isinstance(obj, UploadFile):
            position = obj.file.tell()
            content = obj.file.read()
            obj.file.seek(position)
            return (
                _upload,
                (obj.filename, obj.content_type, content, obj.size, dict(obj.headers)),
            )
        methods = getattr(type(obj), "__stackemic_worker_methods__", None)
        if methods is not None:
            return (_remote_object, self._codec._reference(obj, tuple(methods)))
        return NotImplemented


class _Unpickler(pickle.Unpickler):
    def __init__(self, data: bytes, codec: WorkerCodec) -> None:
        super().__init__(io.BytesIO(data))
        self._codec = codec

    def find_class(self, module: str, name: str) -> Any:
        if module == __name__:
            if name == _graph_class.__name__:
                return self._codec._resolve_class
            if name == _remote_object.__name__:
                return self._codec._remote
            if name == _local_object.__name__:
                return self._codec.local_object
        return super().find_class(module, name)


class WorkerCodec:
    """The values of one side of one line.

    ``subject`` names the endpoint of the current call for errors. Objects that
    crossed by reference stay alive until ``release``, pinned ones for good.
    """

    def __init__(self, application: Any) -> None:
        self.application = application
        self.subject: str | None = None
        self.line: Any = None
        self._objects: dict[int, Any] = {}
        self._pinned: dict[int, Any] = {}
        self.rebuild()

    def rebuild(self) -> None:
        """Key the classes again after the application changed its stacks."""

        self._classes = _graph_classes(self.application)
        self._keys = {cls: key for key, cls in self._classes.items()}

    def encode(self, value: Any) -> bytes:
        buffer = io.BytesIO()
        try:
            _Pickler(buffer, self).dump(value)
        except Exception as exc:
            raise self.transfer_error(exc) from exc
        return buffer.getvalue()

    def transfer_error(self, cause: Exception) -> WorkerTransferError:
        """Name the endpoint whose value did not cross."""

        subject = f" of endpoint '{self.subject}'" if self.subject else ""
        return WorkerTransferError(
            f"A value{subject} cannot be sent between the main process and a worker: {cause}. "
            "Return and pass plain values, or remove the endpoint from workers.py."
        )

    def decode(self, data: bytes) -> Any:
        return _Unpickler(data, self).load()

    def release(self) -> None:
        self._objects.clear()

    def pin(self, obj: Any) -> None:
        """Keep an object reachable after ``release``."""

        self._pinned[id(obj)] = obj

    def local_object(self, object_id: int) -> Any:
        pinned = self._pinned.get(object_id)
        return self._objects[object_id] if pinned is None else pinned

    def _resolve_class(self, key: tuple[Any, ...]) -> type:
        try:
            return self._classes[key]
        except KeyError:
            raise WorkerTransferError(
                f"Class '{key[1]}.{key[2]}' exists in one process and not in the other."
            ) from None

    def _reference(self, obj: Any, methods: tuple[str, ...]) -> tuple[Any, ...]:
        object_id = id(obj)
        self._objects[object_id] = obj
        async_methods = tuple(
            name for name in methods if inspect.iscoroutinefunction(getattr(obj, name))
        )
        attributes = {
            name: getattr(obj, name)
            for name in getattr(type(obj), "__stackemic_worker_attributes__", ())
        }
        return object_id, methods, async_methods, attributes

    def _remote(
        self,
        object_id: int,
        methods: tuple[str, ...],
        async_methods: tuple[str, ...],
        attributes: Mapping[str, Any],
    ) -> RemoteObject:
        return RemoteObject(self, object_id, methods, async_methods, attributes)


class UnavailableValue:
    """Stands for a request value that cannot leave the main process."""

    def __init__(self, name: str) -> None:
        self._name = name

    def __reduce__(self) -> tuple[Any, ...]:
        return (UnavailableValue, (self._name,))

    def _refuse(self) -> NoReturn:
        raise UnavailableInWorkerError(
            f"'{self._name}' cannot be sent to a worker process. "
            "Remove the endpoint from workers.py, or pass a plain value."
        )

    def __getattr__(self, name: str) -> Any:
        if name.startswith("__"):
            raise AttributeError(name)
        return self._refuse()

    def __call__(self, *args: Any, **kwargs: Any) -> Any:
        return self._refuse()

    def __getitem__(self, key: Any) -> Any:
        return self._refuse()

    def __iter__(self) -> Any:
        return self._refuse()

    def __len__(self) -> int:
        return self._refuse()

    def __bool__(self) -> bool:
        return self._refuse()


@dataclass(frozen=True)
class TransportSnapshot:
    """The parts of a transport request that a handler can read in a worker."""

    method: str | None
    url: Any
    headers: Any = field(repr=False)
    client: Any
    state: SimpleNamespace = field(repr=False)


@dataclass(frozen=True)
class CallRequest:
    """An ``ExecutionRequest`` as it travels to a worker."""

    route_id: str
    payload: Mapping[str, Any] = field(repr=False)
    transport_request: TransportSnapshot | None
    headers: Mapping[str, str] = field(repr=False)
    request_id: str | None
    path_params: Mapping[str, Any]
    query_params: Mapping[str, Any] = field(repr=False)
    body: Any = field(repr=False)
    ctx: Mapping[str, Any]
    plugins: Mapping[str, Any]
    state: Mapping[str, Any] = field(repr=False)
    policy_overrides: Mapping[str, Any]
    input_error: StackemicError | None


def snapshot_request(request: ExecutionRequest, codec: WorkerCodec) -> CallRequest:
    """Copy a request into plain values; a value that cannot be sent is marked."""

    def portable(name: str, value: Any) -> Any:
        try:
            codec.encode(value)
        except WorkerTransferError:
            return UnavailableValue(name)
        return value

    def portable_mapping(prefix: str, values: Mapping[str, Any]) -> dict[str, Any]:
        return {key: portable(f"{prefix}.{key}", value) for key, value in values.items()}

    transport = request.transport_request
    snapshot = None
    if transport is not None:
        state = getattr(transport, "state", None)
        values = getattr(state, "_state", None)
        if values is None:
            values = vars(state) if state is not None else {}
        snapshot = TransportSnapshot(
            method=getattr(transport, "method", None),
            url=portable("request.url", getattr(transport, "url", None)),
            headers=CaseInsensitiveHeaders(dict(getattr(transport, "headers", None) or {})),
            client=portable("request.client", getattr(transport, "client", None)),
            state=SimpleNamespace(**portable_mapping("request.state", values)),
        )
    return CallRequest(
        route_id=request.route_spec.id,
        payload=dict(request.payload),
        transport_request=snapshot,
        headers=dict(request.headers),
        request_id=request.request_id,
        path_params=dict(request.path_params),
        query_params=dict(request.query_params),
        body=request.body,
        ctx=portable_mapping("ctx", request.ctx),
        plugins=portable_mapping("plugins", request.plugins),
        state=portable_mapping("state", request.state),
        policy_overrides=dict(request.policy_overrides),
        input_error=request.input_error,
    )


__all__ = [
    "CallRequest",
    "RemoteObject",
    "TransportSnapshot",
    "UnavailableValue",
    "WorkerCodec",
    "snapshot_request",
]
