from __future__ import annotations

from types import SimpleNamespace

from stackemic.adapters.sdk import RuntimeBindings
from stackemic.core.contracts.config import RouteSpec
from stackemic.core.errors import StackemicError
from stackemic.runtime.serve.execution.executor import RouteExecutor


def test_executor_redacts_internal_error_details_by_default() -> None:
    config = SimpleNamespace(models={}, get_handler=lambda _id: None)
    bindings = RuntimeBindings(
        session_dependency=None,
        policy_engine=None,
        events_api=None,
        audit_api=None,
        handler_wrappers=(),
        error_mapper=None,
        backend_name="sqlite",
    )
    executor = RouteExecutor(config, bindings, default_max_body_bytes=1024, debug_errors=False)
    spec = RouteSpec(id="", owner="Thing", path="/thing", http_method="GET", method_name="read")
    result = executor._error_result(
        StackemicError(
            "secret",
            status=500,
            code="internal_error",
            details={"secret": "must-not-leak"},
        ),
        spec,
    )
    assert result.data["detail"]["code"] == "internal_error"
    assert result.data["detail"]["message"] == "Internal server error"
    assert "details" not in result.data["detail"]
