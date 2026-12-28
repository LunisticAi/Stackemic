from __future__ import annotations

from enum import Enum
from types import SimpleNamespace
from typing import Annotated, Any, Literal

import pytest
from pydantic import BaseModel as PydanticModel
from stackemic.adapters.cli.errors import CliInvocationError
from stackemic.adapters.cli.projection.mapping import CliRouteMapping
from stackemic.adapters.cli.request import build_request, build_request_from_route
from stackemic.adapters.cli.runtime.invocation import invoke_command_sync
from stackemic.adapters.cli.runtime.rendering import render_error, render_result
from stackemic.adapters.cli.workspace import bind_cli_workspace
from stackemic.adapters.sdk import ApplicationInvocationContext, ExecutionStreamError
from stackemic.errors import PermissionDeniedError
from stackemic.runtime.serve.execution.response import ExecutionResult, ExecutionStream


def _route_spec(
    method_name: str = "read_item",
    path: str = "/items/{item_id}",
    http_method: str = "GET",
    owner: str = "items",
    **kwargs: Any,
) -> SimpleNamespace:
    return SimpleNamespace(
        id=f"{owner}:{http_method}:{path}",
        owner=owner,
        method_name=method_name,
        path=path,
        http_method=http_method,
        type_info=SimpleNamespace(parameters=kwargs),
        doc={},
        options=SimpleNamespace(stream=False),
        stack_scope_id=None,
    )


class _MockExecutor:
    def __init__(self, result: ExecutionResult | ExecutionStream) -> None:
        self._result = result

    async def execute(self, request: Any) -> ExecutionResult | ExecutionStream:
        return self._result


class _LaneSpec(PydanticModel):
    subjects: list[str]


class _SearchSpec(PydanticModel):
    lanes: _LaneSpec
    limit: int


class _Mode(str, Enum):
    exact = "exact"


def test_build_request_path_params() -> None:
    route = _route_spec()
    req = build_request_from_route(route, {"item_id": "42"})
    assert req.path_params == {"item_id": "42"}
    assert req.query_params == {}
    assert req.payload == {"item_id": "42"}


def test_build_request_captures_bound_workspace(tmp_path) -> None:
    route = _route_spec()

    with bind_cli_workspace(tmp_path):
        request = build_request_from_route(route, {"item_id": "42"})

    assert request.ctx == {
        "transport": "cli",
        "workspace_path": str(tmp_path.resolve()),
    }
    assert request.state["workspace_id"] == str(tmp_path.resolve())
    assert request.transport_request.state.workspace_id == str(tmp_path.resolve())


def test_build_request_path_converter_uses_parameter_name() -> None:
    route = _route_spec(path="/models/{model_id:path}", model_id=str)

    req = build_request_from_route(route, {"model_id": "vendor/model"})

    assert req.path_params == {"model_id": "vendor/model"}
    assert req.query_params == {}


def test_build_request_query_params() -> None:
    route = _route_spec(path="/items", parameters={"filter": str})
    req = build_request_from_route(route, {"filter": "active"})
    assert req.path_params == {}
    assert req.query_params == {"filter": "active"}
    assert req.payload == {"filter": "active"}


def test_build_request_mixed_params() -> None:
    route = _route_spec(path="/users/{user_id}/posts/{post_id}", parameters={"include": str})
    req = build_request_from_route(route, {"user_id": "1", "post_id": "2", "include": "comments"})
    assert req.path_params == {"user_id": "1", "post_id": "2"}
    assert req.query_params == {"include": "comments"}


@pytest.mark.parametrize(
    ("annotation", "raw", "expected"),
    [
        (
            _SearchSpec,
            '{"lanes":{"subjects":["Alice"]},"limit":1}',
            {"lanes": {"subjects": ["Alice"]}, "limit": 1},
        ),
        (list[dict[str, int]], '[{"score":1},{"score":2}]', [{"score": 1}, {"score": 2}]),
        (dict[str, list[int]], '{"scores":[1,2]}', {"scores": [1, 2]}),
        (
            Annotated[_SearchSpec, "request"],
            '{"lanes":{"subjects":[]},"limit":2}',
            {"lanes": {"subjects": []}, "limit": 2},
        ),
    ],
)
def test_build_request_decodes_structured_json_options(
    annotation: Any,
    raw: str,
    expected: Any,
) -> None:
    route = _route_spec(path="/search", spec=annotation)

    request = build_request_from_route(route, {"spec": raw})

    assert request.payload["spec"] == expected
    assert not isinstance(request.payload["spec"], PydanticModel)


def test_build_request_decodes_optional_structured_null() -> None:
    route = _route_spec(path="/search", spec=_SearchSpec | None)

    request = build_request_from_route(route, {"spec": "null"})

    assert "spec" in request.payload
    assert request.payload["spec"] is None


def test_build_request_decodes_structured_union_but_preserves_scalar_branch() -> None:
    route = _route_spec(path="/search", spec=_SearchSpec | str)

    structured = build_request_from_route(
        route,
        {"spec": '{"lanes":{"subjects":["Alice"]},"limit":1}'},
    )
    scalar = build_request_from_route(route, {"spec": "saved-search"})

    assert structured.payload["spec"] == {
        "lanes": {"subjects": ["Alice"]},
        "limit": 1,
    }
    assert scalar.payload["spec"] == "saved-search"


@pytest.mark.parametrize(
    ("annotation", "value"),
    [
        (str, "plain"),
        (int, 3),
        (float, 1.5),
        (bool, True),
        (Literal["exact"], "exact"),
        (_Mode, "exact"),
    ],
)
def test_build_request_preserves_scalar_options(annotation: Any, value: Any) -> None:
    route = _route_spec(path="/search", value=annotation)

    request = build_request_from_route(route, {"value": value})

    assert request.payload["value"] == value


def test_build_request_rejects_malformed_structured_json() -> None:
    route = _route_spec(path="/search", spec=_SearchSpec)

    with pytest.raises(CliInvocationError) as exc:
        build_request_from_route(route, {"spec": '{"lanes":'})

    assert exc.value.code == "invalid_cli_json"
    assert exc.value.status == 422
    assert exc.value.details == {
        "field": "spec",
        "line": 1,
        "column": 10,
        "error": "Expecting value",
    }


def test_build_request_functional() -> None:
    req = build_request(
        method_name="create_item",
        path="/items",
        http_method="POST",
        body={"name": "widget"},
    )
    assert req is not None
    assert req.payload == {"name": "widget"}
    assert req.route_spec.method_name == "create_item"


def test_build_request_uses_request_local_application_context() -> None:
    context = ApplicationInvocationContext(
        headers={"Authorization": "Bearer application-token"},
        request_id="cli-request-1",
        provenance="direct-cli",
    )

    request = build_request_from_route(
        _route_spec(path="/items"),
        {},
        invocation_context=context,
    )

    assert request.headers == {"authorization": "Bearer application-token"}
    assert request.request_id == "cli-request-1"
    assert request.transport_request.headers == {"authorization": "Bearer application-token"}
    assert request.transport_request.state.user is None
    assert request.transport_request.state.stackemic_cli.provenance == "direct-cli"
    assert request.transport_request.state.stackemic_cli.request_id == "cli-request-1"


def test_invoke_command_success() -> None:
    route = _route_spec(path="/items/{item_id}")
    mapping = CliRouteMapping(
        route_spec=route,
        command=("items", "read-item"),
        group="default",
        namespace=(),
        auth="inherit",
        output="json",
        policy_overrides={},
        description=None,
        tags=(),
    )
    executor = _MockExecutor(ExecutionResult(status=200, data={"ok": True}))
    result = invoke_command_sync(mapping=mapping, kwargs={"item_id": "42"}, executor=executor)
    assert '"ok": true' in result


@pytest.mark.asyncio
async def test_invoke_command_sync_is_safe_inside_an_active_event_loop() -> None:
    route = _route_spec(path="/items/{item_id}")
    mapping = CliRouteMapping(
        route_spec=route,
        command=("items", "read-item"),
        group="default",
        namespace=(),
        auth="inherit",
        output="json",
        policy_overrides={},
        description=None,
        tags=(),
    )
    executor = _MockExecutor(ExecutionResult(status=200, data={"ok": True}))

    result = invoke_command_sync(
        mapping=mapping,
        kwargs={"item_id": "42"},
        executor=executor,
    )

    assert '"ok": true' in result


def test_invoke_command_failure() -> None:
    route = _route_spec()
    mapping = CliRouteMapping(
        route_spec=route,
        command=("items", "read-item"),
        group="default",
        namespace=(),
        auth="inherit",
        output="json",
        policy_overrides={},
        description=None,
        tags=(),
    )
    executor = _MockExecutor(
        ExecutionResult(
            status=422,
            data={
                "detail": {
                    "code": "request_validation_failed",
                    "details": {"field": "spec"},
                }
            },
        )
    )
    with pytest.raises(CliInvocationError) as exc:
        invoke_command_sync(mapping=mapping, kwargs={"item_id": "999"}, executor=executor)
    assert exc.value.status == 422
    assert exc.value.code == "request_validation_failed"
    assert exc.value.details == {
        "detail": {
            "code": "request_validation_failed",
            "details": {"field": "spec"},
        }
    }


def test_invoke_command_treats_stream_error_event_as_failure() -> None:
    async def chunks():
        yield {"partial": True}
        raise ExecutionStreamError(
            PermissionDeniedError("Authentication required"),
            {
                "detail": {
                    "code": "permission_denied",
                    "message": "Authentication required",
                    "status": 403,
                }
            },
        )

    route = _route_spec()
    mapping = CliRouteMapping(
        route_spec=route,
        command=("items", "read-item"),
        group="default",
        namespace=(),
        auth="required",
        output="json",
        policy_overrides={},
        description=None,
        tags=(),
    )
    executor = _MockExecutor(ExecutionStream(status=200, chunks=chunks()))

    with pytest.raises(CliInvocationError) as exc:
        invoke_command_sync(mapping=mapping, kwargs={}, executor=executor)

    assert exc.value.code == "permission_denied"
    assert exc.value.details == {
        "detail": {
            "code": "permission_denied",
            "message": "Authentication required",
            "status": 403,
        }
    }


def test_render_result_dict() -> None:
    result = render_result({"ok": True, "value": 42})
    assert '"ok": true' in result
    assert '"value": 42' in result


def test_render_result_none() -> None:
    assert render_result(None) == ""


def test_render_result_string() -> None:
    assert render_result("hello") == "hello"


def test_render_error() -> None:
    error = CliInvocationError(
        "something broke",
        status=422,
        details={"detail": {"code": "request_validation_failed"}},
    )
    msg = render_error(error)
    assert "something broke" in msg
    assert "422" in msg
    assert '"code": "request_validation_failed"' in msg


def test_render_error_prints_a_plain_error_once() -> None:
    detail = {"status": 404, "code": "not_found", "message": "task 9 does not exist"}
    error = CliInvocationError(
        "task 9 does not exist", status=404, code="not_found", details={"detail": detail}
    )
    assert render_error(error) == "Error [not_found, status 404]: task 9 does not exist"

    detail["fields"] = ["title"]
    assert '"fields"' in render_error(error)


def test_render_error_generic() -> None:
    msg = render_error(ValueError("bad value"))
    assert "bad value" in msg
