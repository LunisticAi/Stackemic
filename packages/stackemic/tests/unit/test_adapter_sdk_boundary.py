from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

from stackemic.adapters.sdk import (
    ApplicationInvocationContext,
    RuntimeToolsConfig,
    apply_handler_wrappers,
    transport_input_error_result,
)
from stackemic.core.execution.contracts import TransportInputError


def test_sdk_exports_handler_wrapper_application() -> None:
    assert callable(apply_handler_wrappers)


def test_removed_compatibility_modules_are_absent_and_sdk_contracts_are_canonical() -> None:
    root = Path(__file__).resolve().parents[4]
    removed_modules = (
        "packages/adapters/starlette/src/handler_wrappers.py",
        "packages/stackemic/src/stackemic/runtime/application_service/context.py",
        "packages/stackemic/src/stackemic/runtime/internal/tools.py",
        "packages/stackemic/src/stackemic/runtime/serve/execution/errors.py",
    )

    assert all(not (root / module).exists() for module in removed_modules)
    assert ApplicationInvocationContext.__module__ == "stackemic.adapters.sdk.application_context"
    assert RuntimeToolsConfig.__module__ == "stackemic.adapters.sdk.runtime_tools"
    assert apply_handler_wrappers.__module__ == "stackemic.adapters.sdk.handler_wrappers"
    assert transport_input_error_result.__module__ == "stackemic.adapters.sdk.errors"


def test_transport_input_error_headers_reach_adapter_response() -> None:
    route = SimpleNamespace(http_method="GET", path="/probe", method_name="probe")
    error = TransportInputError(
        429,
        "rate_limited",
        "Try later.",
        headers={"Retry-After": "5"},
    )

    result = transport_input_error_result(error, route)

    assert result.headers == {"Retry-After": "5"}
