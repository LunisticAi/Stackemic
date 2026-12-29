"""A failed request reports to the telemetry of its application, whatever that telemetry accepts."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest
from stackemic.core.contracts.config import RouteOptions, RouteSpec, TypeInfo
from stackemic.core.errors import ValidationError
from stackemic.core.execution.context import RequestContext
from stackemic.core.execution.pipeline import execute_sync
from stackemic.core.identity.ownership import EndpointOwnership

IDENTITY = {"application_id": "billing", "scope": "tenant", "scope_value": "tenant-a"}


def _spec() -> RouteSpec:
    return RouteSpec(
        id="Bill_create",
        path="/bills",
        http_method="POST",
        owner="Bill",
        method_name="create",
        options=RouteOptions(),
        type_info=TypeInfo(parameters={}, return_type=None),
    )


def _fail(request: Any) -> RequestContext:
    def handler() -> None:
        raise ValidationError("bad payload")

    spec = _spec()
    context = RequestContext(
        payload={},
        request=request,
        ownership=EndpointOwnership(
            project_key="project-main", application_id="billing", endpoint_id=spec.id
        ),
    )
    result = execute_sync(spec, handler, context)
    assert result.success is False
    assert isinstance(result.error, ValidationError)
    assert context.failure_code == "validation_failed"
    return context


def _request(instrumentor: Any, state: Any = None) -> SimpleNamespace:
    runtime = SimpleNamespace(_telemetry_instrumentor=instrumentor)
    app = SimpleNamespace(state=SimpleNamespace(stackemic_instance=runtime))
    return SimpleNamespace(state=SimpleNamespace() if state is None else state, app=app)


def test_a_recorder_with_open_keywords_receives_the_project_and_the_activations() -> None:
    calls: list[tuple[str, dict[str, Any]]] = []
    recorder = SimpleNamespace(
        record_error_by_failure_code=lambda code, **fields: calls.append((code, fields))
    )

    _fail(
        _request(
            recorder,
            SimpleNamespace(stackemic_activation_identities=[IDENTITY, "not an identity"]),
        )
    )

    assert calls == [
        (
            "validation_failed",
            {
                "http_method": "POST",
                "endpoint": "create",
                "application_id": "root",
                "project_key": "project-main",
                "activation_identity": (IDENTITY,),
            },
        )
    ]


def test_a_recorder_without_a_readable_signature_receives_only_the_basic_fields() -> None:
    calls: list[dict[str, Any]] = []

    class Recorder:
        __signature__ = "not a signature"

        def __call__(self, code: str, **fields: Any) -> None:
            calls.append({"code": code, **fields})

    _fail(_request(SimpleNamespace(record_error_by_failure_code=Recorder())))

    assert calls == [
        {
            "code": "validation_failed",
            "http_method": "POST",
            "endpoint": "create",
            "application_id": "root",
        }
    ]


def test_a_request_state_that_is_a_mapping_gives_and_keeps_its_identity() -> None:
    calls: list[dict[str, Any]] = []
    recorder = SimpleNamespace(
        record_error_by_failure_code=lambda code, **fields: calls.append(fields)
    )
    state: dict[str, Any] = {"stackemic_activation_identities": (IDENTITY,)}

    _fail(_request(recorder, state))

    assert calls[0]["activation_identity"] == (IDENTITY,)
    assert state["project_key"] == "project-main"
    assert [dict(identity) for identity in state["stackemic_activation_identities"]] == [IDENTITY]


@pytest.mark.parametrize(
    "request_",
    [
        pytest.param(None, id="no request"),
        pytest.param(SimpleNamespace(state=SimpleNamespace()), id="no application"),
        pytest.param(SimpleNamespace(state=None, app=SimpleNamespace()), id="no states"),
        pytest.param(_request(None), id="no telemetry"),
        pytest.param(_request(SimpleNamespace()), id="telemetry without a recorder"),
    ],
)
def test_a_failure_without_telemetry_still_returns_its_own_error(request_: Any) -> None:
    _fail(request_)
