from __future__ import annotations

from types import SimpleNamespace

from stackemic.adapters.sdk import RuntimeBindings
from stackemic.adapters.sdk.errors import internal_error_result
from stackemic.core.contracts.config import RouteSpec
from stackemic.runtime.serve.execution.executor import RouteExecutor


def test_executor_builds_internal_error_payload_with_route_context() -> None:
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
    executor = RouteExecutor(config, bindings, default_max_body_bytes=1024, debug_errors=True)
    spec = RouteSpec(id="", owner="Thing", path="/thing", http_method="GET", method_name="read")
    result = internal_error_result(spec, ValueError("boom"), debug_errors=executor._debug_errors)
    assert result.data["detail"]["route"] == "/thing"
    assert result.data["detail"]["method"] == "read"
