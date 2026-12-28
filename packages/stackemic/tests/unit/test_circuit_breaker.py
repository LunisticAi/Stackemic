"""Tests for circuit breaker."""

import importlib

import pytest


class TestCircuitBreakerDecorator:
    """Tests for @circuit_breaker decorator."""

    def test_basic_decorator(self):
        """Test basic circuit breaker decorator."""
        from stackemic.resilience import circuit_breaker

        @circuit_breaker()
        def call_service():
            return "success"

        assert call_service() == "success"

    def test_decorator_with_name(self):
        """Test circuit breaker with custom name."""
        from stackemic.resilience import circuit_breaker

        @circuit_breaker(name="payment-service")
        def process_payment():
            return "paid"

        assert process_payment() == "paid"

    def test_decorator_with_failure_threshold(self):
        """Test circuit breaker with custom failure threshold."""
        from stackemic.resilience import circuit_breaker

        @circuit_breaker(failure_threshold=3)
        def flaky_service():
            return "ok"

        assert flaky_service() == "ok"

    def test_decorator_with_recovery_timeout(self):
        """Test circuit breaker with custom recovery timeout."""
        from stackemic.resilience import circuit_breaker

        @circuit_breaker(recovery_timeout=60)
        def slow_recovery_service():
            return "recovered"

        assert slow_recovery_service() == "recovered"

    def test_decorator_with_expected_exception(self):
        """Test circuit breaker with expected exception type."""
        from stackemic.resilience import circuit_breaker

        @circuit_breaker(expected_exception=ConnectionError)
        def network_service():
            return "connected"

        assert network_service() == "connected"

    def test_circuit_breaker_exported_from_resilience_module(self):
        """Test that circuit_breaker is exported from resilience module."""
        from stackemic.resilience import circuit_breaker

        assert circuit_breaker is not None
        assert callable(circuit_breaker)


class TestCircuitBreakerBehavior:
    """Tests for circuit breaker state transitions."""

    def test_circuit_opens_after_failures(self):
        """Test that circuit opens after threshold failures."""
        from circuitbreaker import CircuitBreakerError
        from stackemic.resilience import circuit_breaker

        call_count = 0

        @circuit_breaker(name="test-open", failure_threshold=2, recovery_timeout=30)
        def failing_service():
            nonlocal call_count
            call_count += 1
            raise ConnectionError("Service unavailable")

        # First failure
        with pytest.raises(ConnectionError):
            failing_service()

        # Second failure - should open circuit
        with pytest.raises(ConnectionError):
            failing_service()

        # Third call - circuit should be open
        with pytest.raises(CircuitBreakerError):
            failing_service()

        # Function should only have been called twice
        assert call_count == 2

    def test_circuit_with_fallback(self):
        """Test circuit breaker with fallback function configured."""
        from stackemic.resilience import circuit_breaker

        def fallback_fn():
            return "fallback"

        # Just verify the decorator accepts fallback_function parameter
        @circuit_breaker(
            name="test-fallback-config", failure_threshold=5, fallback_function=fallback_fn
        )
        def service_with_fallback():
            return "success"

        # Function should work normally when not failing
        result = service_with_fallback()
        assert result == "success"

    def test_successful_calls_dont_trip_circuit(self):
        """Test that successful calls don't trip the circuit."""
        from stackemic.resilience import circuit_breaker

        call_count = 0

        @circuit_breaker(name="test-success", failure_threshold=2)
        def successful_service():
            nonlocal call_count
            call_count += 1
            return "success"

        # Multiple successful calls should all work
        for _ in range(10):
            assert successful_service() == "success"

        assert call_count == 10


class TestCircuitBreakerAsync:
    """Tests for async circuit breaker."""

    @pytest.mark.asyncio
    async def test_async_circuit_breaker(self):
        """Test circuit breaker with async function."""
        from stackemic.resilience import circuit_breaker

        @circuit_breaker(name="test-async")
        async def async_service():
            return "async-success"

        result = await async_service()
        assert result == "async-success"

    @pytest.mark.asyncio
    async def test_async_circuit_opens_on_failure(self):
        """Test async circuit opens after failures."""
        from circuitbreaker import CircuitBreakerError
        from stackemic.resilience import circuit_breaker

        @circuit_breaker(name="test-async-open", failure_threshold=1)
        async def async_failing_service():
            raise ConnectionError("Async service down")

        with pytest.raises(ConnectionError):
            await async_failing_service()

        with pytest.raises(CircuitBreakerError):
            await async_failing_service()


class TestCircuitBreakerAvailability:
    """Tests for circuit breaker availability check."""

    def test_circuitbreaker_available_flag(self):
        """The dev environment installs circuitbreaker, so the flag is set."""
        from stackemic.resilience import CIRCUITBREAKER_AVAILABLE

        assert CIRCUITBREAKER_AVAILABLE is True

    def test_import_error_when_not_available(self, monkeypatch):
        """Without circuitbreaker, the decorator names the missing package."""
        from stackemic.resilience import circuit_breaker as circuit_breaker_module

        module = importlib.import_module("stackemic.resilience.circuit_breaker")
        monkeypatch.setattr(module, "CIRCUITBREAKER_AVAILABLE", False)

        with pytest.raises(ImportError, match="circuitbreaker is required"):
            circuit_breaker_module()
