from __future__ import annotations

import pytest
from stackemic.plugins.telemetry.config import TelemetryConfig
from stackemic.plugins.telemetry.instrumentor import OTEL_AVAILABLE, Instrumentor

pytestmark = pytest.mark.skipif(not OTEL_AVAILABLE, reason="OpenTelemetry is not installed")


class _Metric:
    def __init__(self) -> None:
        self.calls: list[tuple[float, dict[str, str]]] = []

    def add(self, value, attributes=None) -> None:
        self.calls.append((value, attributes))

    def record(self, value, attributes=None) -> None:
        self.calls.append((value, attributes))


class _Meter:
    def __init__(self) -> None:
        self.metrics: dict[str, _Metric] = {}

    def _make(self, name, **_kwargs) -> _Metric:
        return self.metrics.setdefault(name, _Metric())

    create_counter = create_histogram = create_up_down_counter = _make


def _instrumentor() -> tuple[Instrumentor, _Meter]:
    meter = _Meter()
    instrumentor = Instrumentor(config=TelemetryConfig(metrics_enabled=True))
    instrumentor._meter = meter
    instrumentor.instrument()
    return instrumentor, meter


def test_embedding_metrics_are_created() -> None:
    _, meter = _instrumentor()

    assert {
        "stackemic.embedding.texts",
        "stackemic.embedding.tokens",
        "stackemic.embedding.cache_hits",
        "stackemic.embedding.cache_misses",
        "stackemic.embedding.batch_duration",
    } <= set(meter.metrics)


def test_batch_records_texts_tokens_and_duration() -> None:
    instrumentor, meter = _instrumentor()
    attributes = {"embedding": "semantic", "role": "document"}

    instrumentor.record_embedding_batch(
        embedding="semantic", role="document", texts=4, tokens=30, seconds=0.25
    )

    assert meter.metrics["stackemic.embedding.texts"].calls == [(4, attributes)]
    assert meter.metrics["stackemic.embedding.tokens"].calls == [(30, attributes)]
    assert meter.metrics["stackemic.embedding.batch_duration"].calls == [(0.25, attributes)]


def test_batch_without_a_token_count_records_no_tokens() -> None:
    instrumentor, meter = _instrumentor()

    instrumentor.record_embedding_batch(
        embedding="semantic", role="query", texts=1, tokens=None, seconds=0.01
    )

    assert meter.metrics["stackemic.embedding.tokens"].calls == []
    assert len(meter.metrics["stackemic.embedding.texts"].calls) == 1


def test_cache_records_hits_and_misses_separately() -> None:
    instrumentor, meter = _instrumentor()
    attributes = {"embedding": "semantic", "role": "query"}

    instrumentor.record_embedding_cache(embedding="semantic", role="query", hits=3, misses=0)
    instrumentor.record_embedding_cache(embedding="semantic", role="query", hits=0, misses=2)

    assert meter.metrics["stackemic.embedding.cache_hits"].calls == [(3, attributes)]
    assert meter.metrics["stackemic.embedding.cache_misses"].calls == [(2, attributes)]


def test_recording_before_instrumentation_is_a_no_op() -> None:
    instrumentor = Instrumentor(config=TelemetryConfig(metrics_enabled=False))

    instrumentor.record_embedding_batch(
        embedding="semantic", role="query", texts=1, tokens=1, seconds=0.1
    )
    instrumentor.record_embedding_cache(embedding="semantic", role="query", hits=1, misses=1)
