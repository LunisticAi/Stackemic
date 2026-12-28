"""Values that cross the line between the main process and a worker."""

from __future__ import annotations

import io
from contextvars import ContextVar
from types import SimpleNamespace
from typing import Any

import pytest
from stackemic import BaseModel, DownloadFile, Stack, Stackemic, UploadFile
from stackemic.core.errors import (
    DatabaseBusyError,
    PermissionDeniedError,
    StackemicError,
    UnavailableInWorkerError,
    ValidationError,
    WorkerTransferError,
)
from stackemic.core.errors.mapping import (
    MappedException,
    WorkerHandlerFailure,
    normalize_exception,
)
from stackemic.core.execution.contracts import ExecutionRequest
from stackemic.core.factories import Factory
from stackemic.databases import SQLite
from stackemic.runtime.workers.wire import RemoteObject, WorkerCodec, snapshot_request
from stackemic.schema import ForeignKey, Integer, Mapped, String, mapped_column, relationship


class WireBook(Stack(BaseModel)):
    __tablename__ = "wire_books"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    author_id: Mapped[int] = mapped_column(Integer, ForeignKey("wire_authors.id"))


class WireAuthor(Stack(BaseModel)):
    __tablename__ = "wire_authors"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    name: Mapped[str] = mapped_column(String)
    books: Mapped[list["WireBook"]] = relationship(WireBook)


class WireCatalog(Factory):
    def load(self):
        return SimpleNamespace(entries=[SimpleNamespace(name="Alpha")])

    for entry in data.entries:  # noqa: F821

        class Item(Stack(BaseModel)):
            __name__ = f"{entry.name}WireItem"  # noqa: F821
            __tablename__ = "wire_items"

            id: Mapped[int] = mapped_column(Integer, primary_key=True)


class CustomError(StackemicError):
    status = 418
    code = "custom"

    def __init__(self, first: str, second: str) -> None:
        super().__init__(f"{first} {second}", details={"first": first})
        self.second = second


class Store:
    __stackemic_worker_methods__ = ("get",)
    __stackemic_worker_attributes__ = ("scope",)

    def __init__(self) -> None:
        self.scope = "session"

    def get(self, key: str) -> str:
        return key


def _application() -> Stackemic:
    return Stackemic(
        "wire",
        stacks=[WireAuthor, WireBook],
        factories=[WireCatalog],
        database=SQLite(),
        mode="dev",
        schema_management={"mode": "bootstrap"},
    )


@pytest.fixture(scope="module")
def codecs() -> tuple[WorkerCodec, WorkerCodec]:
    # Two applications stand for the two processes: each generates its own Factory classes.
    return WorkerCodec(_application()), WorkerCodec(_application())


def _generated(codec: WorkerCodec) -> type:
    (generated,) = [
        stack for stack in codec.application._stacks if stack.__name__.endswith("WireItem")
    ]
    return generated


def _cross(codecs, value: Any) -> Any:
    main, worker = codecs
    return worker.decode(main.encode(value))


def test_an_orm_instance_keeps_its_loaded_relationship(codecs) -> None:
    author = WireAuthor(id=1, name="Ada", books=[WireBook(id=2, author_id=1)])

    crossed = _cross(codecs, author)

    assert isinstance(crossed, WireAuthor)
    assert (crossed.name, [book.id for book in crossed.books]) == ("Ada", [2])


def test_a_factory_class_instance_gets_the_class_of_the_other_process(codecs) -> None:
    main, worker = codecs
    assert _generated(main) is not _generated(worker)

    crossed = worker.decode(main.encode([_generated(main)(id=3), _generated(main)]))

    assert type(crossed[0]) is _generated(worker)
    assert crossed[0].id == 3
    assert crossed[1] is _generated(worker)


def test_an_upload_keeps_the_bytes_from_its_position(codecs) -> None:
    upload = UploadFile(
        filename="a.txt",
        content_type="text/plain",
        file=io.BytesIO(b"skip-content"),
        size=12,
        headers={"x-part": "1"},
    )
    upload.file.seek(5)

    crossed = _cross(codecs, upload)

    assert crossed.read_sync() == b"content"
    assert (crossed.filename, crossed.content_type, crossed.size) == ("a.txt", "text/plain", 12)
    assert crossed.headers == {"x-part": "1"}
    assert upload.file.tell() == 5


def test_a_download_file_crosses(codecs) -> None:
    file = DownloadFile.from_bytes(b"body", filename="a.bin")

    assert _cross(codecs, file) == file


@pytest.mark.parametrize(
    "error",
    [
        DatabaseBusyError(),
        CustomError("one", "two"),
        PermissionDeniedError("no"),
        ValidationError("bad"),
    ],
    ids=lambda error: type(error).__name__,
)
def test_a_stackemic_error_is_rebuilt_without_its_constructor(codecs, error) -> None:
    crossed = _cross(codecs, error)

    assert type(crossed) is type(error)
    assert crossed.to_dict() == error.to_dict()
    assert vars(crossed) == vars(error)


def test_an_object_passed_by_reference_becomes_a_remote_object(codecs) -> None:
    main, worker = codecs
    store = Store()

    remote = _cross(codecs, store)

    assert isinstance(remote, RemoteObject)
    assert remote.scope == "session"
    assert main.decode(worker.encode(remote)) is store
    with pytest.raises(AttributeError):
        remote.other
    main.release()


def test_a_value_that_cannot_be_sent_names_the_endpoint(codecs) -> None:
    main, _worker = codecs
    main.subject = "WireAuthor.list"

    with pytest.raises(WorkerTransferError, match="WireAuthor.list") as raised:
        main.encode(lambda: None)

    assert "workers.py" in str(raised.value)
    assert raised.value.code == "worker_value_not_transferable"


def test_a_request_snapshot_replaces_only_the_values_that_cannot_be_sent(codecs) -> None:
    token = ContextVar("wire-token").set("frame")
    user = SimpleNamespace(id=7)
    transport = SimpleNamespace(
        method="GET",
        url="http://test/authors",
        headers={"Authorization": "Bearer secret-value"},
        client=("127.0.0.1", 1),
        state=SimpleNamespace(user=user, frame=token),
    )
    request = ExecutionRequest(
        route_spec=SimpleNamespace(id="route-1"),
        payload={"name": "secret-payload"},
        transport_request=transport,
        headers=transport.headers,
        state={"user": user},
    )

    snapshot = snapshot_request(request, codecs[0])
    crossed = _cross(codecs, snapshot)

    assert crossed.route_id == "route-1"
    assert crossed.payload == {"name": "secret-payload"}
    assert crossed.transport_request.method == "GET"
    assert crossed.transport_request.headers["authorization"] == "Bearer secret-value"
    assert crossed.transport_request.state.user is crossed.state["user"]
    with pytest.raises(UnavailableInWorkerError, match="frame"):
        crossed.transport_request.state.frame.var
    assert "secret" not in repr(snapshot)


def test_a_handler_failure_of_a_worker_keeps_its_mapping() -> None:
    mapped = MappedException(
        error=DatabaseBusyError(),
        failure_code="database_busy",
        log_exception=RuntimeError("unused"),
    )
    failure = WorkerHandlerFailure(mapped.error, mapped.failure_code, "Traceback: worker line 3")

    normalized = normalize_exception(failure, None, {}, None)

    assert normalized.error is mapped.error
    assert normalized.failure_code == "database_busy"
    assert normalized.log_exception is failure
    assert str(failure) == "Traceback: worker line 3"
