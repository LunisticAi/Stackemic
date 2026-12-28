from __future__ import annotations

from types import SimpleNamespace

import pytest
from stackemic import ErrorMapping, ErrorMappings, Stackemic
from stackemic.core.errors import DatabaseBusyError, RequestTimeoutError
from stackemic.core.errors.mapping import (
    normalize_error_mappings,
    normalize_exception,
)
from stackemic.errors import StackemicError


class DomainError(Exception):
    def __init__(
        self,
        message: str,
        *,
        code: str = "domain_error",
        details: dict[str, object] | None = None,
    ) -> None:
        super().__init__(message)
        self.message = message
        self.code = code
        self.details = details or {}


class ParentError(DomainError):
    pass


class ChildError(ParentError):
    pass


class SecondaryError(DomainError):
    pass


class MultiError(ChildError, SecondaryError):
    pass


ROUTE = SimpleNamespace(id="Errors.raise_error")


def test_error_mapping_types_are_public() -> None:
    definition: ErrorMapping = {"status": 409}
    mappings: ErrorMappings = {DomainError: definition}

    assert mappings[DomainError]["status"] == 409


@pytest.mark.parametrize(
    ("error_mappings", "message"),
    [
        ([], "error_mappings must be a mapping"),
        ({"DomainError": {"status": 400}}, "keys must be Exception classes"),
        ({KeyboardInterrupt: {"status": 400}}, "keys must be Exception classes"),
        ({StackemicError: {"status": 400}}, "StackemicError subclasses"),
        ({DomainError: 400}, "must be a mapping"),
        ({DomainError: {}}, "must contain exactly 'status'"),
        ({DomainError: {"status": 400, "code": "bad"}}, "must contain exactly 'status'"),
        ({DomainError: {"status": True}}, "must be an integer"),
        ({DomainError: {"status": 399}}, "between 400 and 599"),
        ({DomainError: {"status": 600}}, "between 400 and 599"),
    ],
)
def test_error_mapping_configuration_fails_fast(error_mappings, message: str) -> None:
    with pytest.raises((TypeError, ValueError), match=message):
        normalize_error_mappings(error_mappings)


def test_stackemic_constructor_validates_mappings_before_composition() -> None:
    with pytest.raises(ValueError, match="between 400 and 599"):
        Stackemic(
            "invalid-error-mappings",
            error_mappings={DomainError: {"status": 200}},
        )


def test_normalized_error_mappings_are_immutable_snapshots() -> None:
    definition = {"status": 409}
    source = {DomainError: definition}

    normalized = normalize_error_mappings(source)
    definition["status"] = 422
    source.clear()

    assert normalized[DomainError] == 409
    with pytest.raises(TypeError):
        normalized[DomainError] = 400  # type: ignore[index]


def test_declarative_mapping_preserves_registered_error_contract() -> None:
    error = DomainError(
        "workspace changed",
        code="workspace_conflict",
        details={"retryable": True},
    )

    mapped = normalize_exception(
        error,
        ROUTE,
        normalize_error_mappings({DomainError: {"status": 409}}),
        None,
    )

    assert mapped.error.status == 409
    assert str(mapped.error) == "workspace changed"
    assert mapped.error.code == "workspace_conflict"
    assert mapped.error.details == {"retryable": True}
    assert mapped.failure_code == "workspace_conflict"
    assert mapped.log_exception is error


def test_most_specific_declarative_mapping_follows_exception_mro() -> None:
    mappings = normalize_error_mappings(
        {
            DomainError: {"status": 400},
            SecondaryError: {"status": 403},
            ParentError: {"status": 409},
            ChildError: {"status": 422},
        }
    )

    mapped = normalize_exception(
        MultiError("invalid", code="multi_error"),
        ROUTE,
        mappings,
        None,
    )

    assert MultiError.__mro__.index(ChildError) < MultiError.__mro__.index(SecondaryError)
    assert mapped.error.status == 422


def test_declarative_mapping_precedes_callable_mapper() -> None:
    calls: list[Exception] = []
    error = DomainError("invalid", code="mapped_declaratively")

    mapped = normalize_exception(
        error,
        ROUTE,
        normalize_error_mappings({DomainError: {"status": 400}}),
        lambda exc, route: (
            calls.append(exc) or StackemicError("wrong path", status=418, code="callable_mapper")
        ),
    )

    assert mapped.error.status == 400
    assert mapped.error.code == "mapped_declaratively"
    assert calls == []


def test_callable_mapper_handles_only_unregistered_exceptions() -> None:
    error = LookupError("missing")
    calls: list[Exception] = []

    mapped = normalize_exception(
        error,
        ROUTE,
        normalize_error_mappings({DomainError: {"status": 400}}),
        lambda exc, route: (
            calls.append(exc) or StackemicError("not found", status=404, code="not_found")
        ),
    )

    assert mapped.error.status == 404
    assert mapped.error.code == "not_found"
    assert calls == [error]


def test_database_error_mapper_precedes_application_error_surfaces() -> None:
    error = RuntimeError("database is locked")
    application_calls: list[Exception] = []

    mapped = normalize_exception(
        error,
        ROUTE,
        normalize_error_mappings({RuntimeError: {"status": 418}}),
        lambda exc, route: application_calls.append(exc) or None,
        database_error_mapper=lambda exc: DatabaseBusyError(),
    )

    assert mapped.error.status == 503
    assert mapped.error.code == "database_busy"
    assert str(mapped.error) == "Database is busy"
    assert application_calls == []


def test_stackemic_error_bypasses_both_mapping_surfaces() -> None:
    error = StackemicError("conflict", status=409, code="native")
    calls: list[Exception] = []

    mapped = normalize_exception(
        error,
        ROUTE,
        normalize_error_mappings({DomainError: {"status": 400}}),
        lambda exc, route: calls.append(exc) or None,
    )

    assert mapped.error is error
    assert calls == []


@pytest.mark.parametrize(
    "error",
    [
        DomainError("invalid", code=""),
        DomainError("invalid", details={"safe": True}),
    ],
)
def test_invalid_registered_error_contract_fails_closed(error: DomainError) -> None:
    if error.details:
        error.details = ["not", "a", "mapping"]

    mapped = normalize_exception(
        error,
        ROUTE,
        normalize_error_mappings({DomainError: {"status": 400}}),
        lambda exc, route: StackemicError("must not run", status=418),
    )

    assert mapped.error.status == 500
    assert mapped.error.code == "error_mapping_failed"
    assert mapped.failure_code == "error_mapping_failed"


def test_cancellation_failure_replaces_only_unclassified_exceptions() -> None:
    cancellation_failure = RequestTimeoutError("Request deadline passed")
    unclassified = RuntimeError("connection reset during cancelled query")

    mapped = normalize_exception(
        unclassified,
        ROUTE,
        normalize_error_mappings({}),
        None,
        cancellation_failure=cancellation_failure,
    )

    assert mapped.error is cancellation_failure
    assert mapped.failure_code == "request_timeout"
    assert mapped.log_exception is unclassified


def test_application_mappings_win_over_cancellation_failure() -> None:
    cancellation_failure = RequestTimeoutError("Request deadline passed")

    declared = normalize_exception(
        DomainError("conflict"),
        ROUTE,
        normalize_error_mappings({DomainError: {"status": 409}}),
        None,
        cancellation_failure=cancellation_failure,
    )
    mapper = normalize_exception(
        ValueError("bad input"),
        ROUTE,
        normalize_error_mappings({}),
        lambda _exc, _route: StackemicError("bad input", status=400, code="bad_input"),
        cancellation_failure=cancellation_failure,
    )
    database = normalize_exception(
        RuntimeError("locked"),
        ROUTE,
        normalize_error_mappings({}),
        None,
        database_error_mapper=lambda _exc: DatabaseBusyError(),
        cancellation_failure=cancellation_failure,
    )

    assert declared.error.status == 409
    assert mapper.error.code == "bad_input"
    assert database.error.code == "database_busy"
