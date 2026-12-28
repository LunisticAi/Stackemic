from __future__ import annotations

import importlib


def test_resilience_public_import_surface() -> None:
    mod = importlib.import_module("stackemic.resilience")
    assert hasattr(mod, "circuit_breaker")
    assert hasattr(mod, "CIRCUITBREAKER_AVAILABLE")
    assert hasattr(mod, "CircuitBreakerError")
