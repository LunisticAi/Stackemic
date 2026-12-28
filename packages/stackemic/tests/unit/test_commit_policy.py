from __future__ import annotations

import pytest
from stackemic.core.contracts.commit import CommitPolicy
from stackemic.core.contracts.config import RouteOptions, RouteSpec
from stackemic.runtime.network_tasks import NetworkTaskOperationSpec
from stackemic.runtime.serve.execution.managed import PrivateMethodSpec
from stackemic.runtime.serve.execution.payload import CallableInputContract


def _route(
    *,
    http_method: str,
    stream: bool = False,
    policies: dict | None = None,
) -> RouteSpec:
    return RouteSpec(
        id=f"Thread:{http_method}:/thread",
        owner="Thread",
        path="/thread",
        http_method=http_method,
        method_name="run",
        options=RouteOptions(stream=stream, policies=policies or {}),
    )


@pytest.mark.parametrize(
    "http_method, stream, policies, expected",
    [
        ("POST", False, None, CommitPolicy.COMMIT_ON_SUCCESS),
        ("PUT", False, None, CommitPolicy.COMMIT_ON_SUCCESS),
        ("PATCH", False, None, CommitPolicy.COMMIT_ON_SUCCESS),
        ("DELETE", False, None, CommitPolicy.COMMIT_ON_SUCCESS),
        ("GET", False, None, CommitPolicy.EXPLICIT_ONLY),
        ("WEBSOCKET", False, None, CommitPolicy.COMMIT_ON_SUCCESS),
        ("POST", True, None, CommitPolicy.EXPLICIT_ONLY),
        ("POST", False, {"idempotency": {"enabled": True}}, CommitPolicy.RUNTIME_ONLY),
        ("POST", False, {"idempotency": {"enabled": False}}, CommitPolicy.COMMIT_ON_SUCCESS),
    ],
)
def test_route_commit_policy_matrix(
    http_method: str,
    stream: bool,
    policies: dict | None,
    expected: CommitPolicy,
) -> None:
    route = _route(http_method=http_method, stream=stream, policies=policies)
    assert route.commit_policy is expected


def test_private_method_spec_commits_on_success() -> None:
    spec = PrivateMethodSpec(
        id="global:Thread.run",
        stack_scope_id="",
        stack_name="Thread",
        stack_cls=object,
        owner="Thread",
        owner_model=object,
        owner_model_id="global:Thread",
        method_name="run",
        handler=lambda: None,
        type_info=None,
        input_contract=CallableInputContract(
            accepts_kwargs=False, allowed=frozenset(), required=frozenset()
        ),
        watchers={},
    )
    assert spec.commit_policy is CommitPolicy.COMMIT_ON_SUCCESS


def test_http_decorators_refuse_the_removed_auto_commit_option() -> None:
    from stackemic import POST

    with pytest.raises(TypeError, match="auto_commit"):
        POST("x", auto_commit=False)


def test_network_task_operation_spec_commits_on_success() -> None:
    spec = NetworkTaskOperationSpec(
        id="network:Thread:run",
        stack_name="Thread",
        owner="Thread",
        method_name="run",
        path="",
        handler=lambda: None,
        name="run",
        permission=None,
        ttl_seconds=30.0,
        scope="local",
    )
    assert spec.commit_policy is CommitPolicy.COMMIT_ON_SUCCESS
