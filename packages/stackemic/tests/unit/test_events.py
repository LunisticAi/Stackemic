"""Unit tests for instance-scoped events API."""

from __future__ import annotations

import asyncio
import gc
import warnings

import pytest
import stackemic.runtime.serve.context_services.events as events_module
from stackemic.runtime.serve.context_services.events import (
    EventBus,
    EventContext,
    EventsAPI,
    clear_current_events_api,
    clear_event_context,
    get_current_events_api,
    set_current_events_api,
    set_event_context,
)

PYTEST_UNRAISABLE_WARNING = getattr(pytest, "PytestUnraisableExceptionWarning", None)


def _is_pytest_unraisable_warning(warning: warnings.WarningMessage) -> bool:
    return (
        PYTEST_UNRAISABLE_WARNING is not None and warning.category is PYTEST_UNRAISABLE_WARNING
    ) or warning.category.__name__ == "PytestUnraisableExceptionWarning"


def _drain_pending_resource_warnings() -> None:
    with warnings.catch_warnings(record=True):
        warnings.simplefilter("always")
        gc.collect()
        gc.collect()


class TestEventBus:
    def setup_method(self):
        self.bus = EventBus()

    def test_subscribe_with_decorator(self):
        @self.bus.on("order.created")
        def on_order(payload):
            return payload

        assert self.bus.has_handlers("order.created") is True
        assert self.bus.listeners("order.created")[0] is on_order

    def test_subscribe_programmatically(self):
        def on_order(payload):
            return payload

        self.bus.subscribe("order.created", on_order)

        assert self.bus.has_handlers("order.created") is True
        assert self.bus.listeners("order.created")[0] is on_order

    def test_unsubscribe(self):
        def on_order(payload):
            return payload

        self.bus.subscribe("order.created", on_order)
        self.bus.unsubscribe("order.created", on_order)

        assert self.bus.has_handlers("order.created") is False
        assert self.bus.listeners("order.created") == []

    @pytest.mark.asyncio
    async def test_emit_wait_respects_priority(self):
        called = []

        @self.bus.on("order.created", priority=0)
        def low(_payload):
            called.append("low")
            return "low"

        @self.bus.on("order.created", priority=20)
        def high(_payload):
            called.append("high")
            return "high"

        results = await self.bus.emit("order.created", {"id": 1})

        assert called == ["high", "low"]
        assert results == ["high", "low"]

    @pytest.mark.asyncio
    async def test_emit_has_no_fire_and_forget_mode(self):
        called = []

        @self.bus.on("order.created")
        async def slow(_payload):
            await asyncio.sleep(0.01)
            called.append("done")

        with pytest.raises(TypeError, match="wait"):
            await self.bus.emit("order.created", {"id": 1}, wait=False)
        assert called == []

    def test_emit_sync(self):
        @self.bus.on("order.created")
        def handler(payload):
            return payload["id"]

        results = self.bus.emit_sync("order.created", {"id": 42})
        assert results == [42]

    def test_emit_sync_releases_event_resources(self):
        @self.bus.on("order.created")
        def handler(payload):
            return payload["id"]

        _drain_pending_resource_warnings()
        with warnings.catch_warnings(record=True) as captured:
            warnings.simplefilter("always")
            results = self.bus.emit_sync("order.created", {"id": 42})
            gc.collect()

        assert results == [42]
        assert not any(
            item.category is ResourceWarning and "unclosed" in str(item.message).lower()
            for item in captured
        )
        assert not any(
            _is_pytest_unraisable_warning(item) and "unclosed" in str(item.message).lower()
            for item in captured
        )

    @pytest.mark.asyncio
    async def test_emit_sync_raises_when_loop_running(self):
        @self.bus.on("order.created")
        async def handler(_payload):
            return "ok"

        with pytest.raises(RuntimeError, match="emit_sync\\(\\) cannot be used"):
            self.bus.emit_sync("order.created", {"id": 1})


class TestEventsApi:
    def setup_method(self):
        clear_current_events_api()
        clear_event_context()
        self.events_api = EventsAPI()

    def teardown_method(self):
        clear_current_events_api()
        clear_event_context()

    def test_current_requires_context(self):
        with pytest.raises(RuntimeError, match="No active events context"):
            get_current_events_api()

    def test_current_returns_bound_api(self):
        set_current_events_api(self.events_api)
        assert get_current_events_api() is self.events_api
        assert self.events_api.current() is self.events_api

    @pytest.mark.asyncio
    async def test_emit_infers_event_name_from_context(self):
        received = []

        self.events_api.subscribe("support.order.create", lambda payload: received.append(payload))
        set_event_context(
            EventContext(
                stack="support",
                owner="Order",
                endpoint="create",
                path="/api/orders/create",
                http_method="POST",
            )
        )

        results = await self.events_api.emit_async({"id": "A-1"})

        assert results == [None]
        assert received == [{"id": "A-1"}]

    @pytest.mark.asyncio
    async def test_emit_one_argument_can_be_string_payload(self):
        received = []

        self.events_api.subscribe("support.order.create", lambda payload: received.append(payload))
        set_event_context(
            EventContext(
                stack="support",
                owner="Order",
                endpoint="create",
                path="/api/orders/create",
                http_method="POST",
            )
        )

        await self.events_api.emit_async("hello")
        assert received == ["hello"]

    @pytest.mark.asyncio
    async def test_emit_with_two_args_uses_explicit_event_name(self):
        received = []

        self.events_api.subscribe("order.created", lambda payload: received.append(payload))
        set_event_context(
            EventContext(
                stack="support",
                owner="Order",
                endpoint="create",
                path="/api/orders/create",
                http_method="POST",
            )
        )

        await self.events_api.emit_async("order.created", {"id": "A-1"})
        assert received == [{"id": "A-1"}]

    @pytest.mark.asyncio
    async def test_emit_with_two_args_requires_string_name(self):
        with pytest.raises(ValueError, match="non-empty event name string"):
            await self.events_api.emit_async(123, {"id": "A-1"})

    def test_emit_without_context_requires_explicit_name(self):
        with pytest.raises(RuntimeError, match="Cannot infer event name"):
            self.events_api.emit_now({"id": 1})

    def test_emit_name_normalization(self):
        context = EventContext(
            stack="HelpDesk",
            owner="MessageRun",
            endpoint="createEvent",
            path="/api/message_runs/create",
            http_method="POST",
        )
        assert context.inferred_name == "help_desk.message_run.create_event"

    def test_emit_runs_sync_without_loop(self):
        received = []
        self.events_api.subscribe("support.order.create", lambda payload: received.append(payload))
        set_event_context(
            EventContext(
                stack="support",
                owner="Order",
                endpoint="create",
                path="/api/orders/create",
                http_method="POST",
            )
        )

        results = self.events_api.emit({"id": "A-1"})
        assert results == [None]
        assert received == [{"id": "A-1"}]

    def test_emit_sync_releases_event_resources(self):
        received = []
        self.events_api.subscribe("support.order.create", lambda payload: received.append(payload))
        set_event_context(
            EventContext(
                stack="support",
                owner="Order",
                endpoint="create",
                path="/api/orders/create",
                http_method="POST",
            )
        )

        _drain_pending_resource_warnings()
        with warnings.catch_warnings(record=True) as captured:
            warnings.simplefilter("always")
            results = self.events_api.emit({"id": "A-1"})
            gc.collect()

        assert results == [None]
        assert received == [{"id": "A-1"}]
        assert not any(
            item.category is ResourceWarning and "unclosed" in str(item.message).lower()
            for item in captured
        )
        assert not any(
            _is_pytest_unraisable_warning(item) and "unclosed" in str(item.message).lower()
            for item in captured
        )

    @pytest.mark.asyncio
    async def test_emit_returns_awaitable_without_scheduling_inside_running_loop(self):
        received = []
        self.events_api.subscribe("support.order.create", lambda payload: received.append(payload))
        set_event_context(
            EventContext(
                stack="support",
                owner="Order",
                endpoint="create",
                path="/api/orders/create",
                http_method="POST",
            )
        )

        operation = self.events_api.emit({"id": "A-1"})
        assert asyncio.iscoroutine(operation)
        assert received == []
        results = await operation
        assert results == [None]
        assert received == [{"id": "A-1"}]

    def test_legacy_global_helpers_removed(self):
        assert not hasattr(events_module, "event")
        assert not hasattr(events_module, "emit")
