from __future__ import annotations

import importlib

import pytest
from stackemic import GET
from stackemic.core.context.endpoint import EndpointContext
from stackemic.core.execution.contracts import ExecutionResult, ExecutionStream
from stackemic.runtime.serve.context_services.events import EventBus


def test_callable_background_queue_surface_is_removed() -> None:
    for module_name in (
        "stackemic.runtime.serve.context_services.background",
        "stackemic.plugins.builtin.background",
    ):
        with pytest.raises(ModuleNotFoundError):
            importlib.import_module(module_name)

    assert not hasattr(EndpointContext, "background_tasks")
    assert "background_tasks" not in ExecutionResult.__dataclass_fields__
    assert "background_tasks" not in ExecutionStream.__dataclass_fields__


def test_http_decorators_reject_removed_background_option() -> None:
    with pytest.raises(TypeError, match="background"):
        GET(background=True)


@pytest.mark.asyncio
async def test_events_reject_fire_and_forget_wait_option() -> None:
    bus = EventBus()
    with pytest.raises(TypeError, match="wait"):
        await bus.emit("event", wait=False)
