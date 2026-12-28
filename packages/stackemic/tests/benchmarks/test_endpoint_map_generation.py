"""Endpoint-map generation benchmark scenarios.

These scenarios measure generator performance for multi-verb same-path endpoints
at a fixed scale and assert stable performance envelopes under repeated runs.
"""

from __future__ import annotations

import tempfile
import time
from pathlib import Path
from typing import Any, Dict, Iterable, List, Tuple

from stackemic.runtime.codegen.artifacts.client_generation.generator import (
    ClientGenerationOptions,
    generate_typescript,
)


def _build_multi_verb_dataset(
    *, stack_count: int = 220
) -> Tuple[dict[str, Any], dict[str, Any], dict[str, Any], dict[str, Any], dict[str, Any]]:
    openapi: Dict[str, Any] = {"paths": {}}
    model_catalog: Dict[str, Dict[str, Any]] = {}
    stack_catalog: Dict[str, Dict[str, Any]] = {}
    manifest = {
        "application": {"id": "benchmark", "root": str(Path.cwd())},
        "applications": {},
        "module": "__benchmark__",
        "base_url": "/api",
    }
    router: Dict[str, Any] = {
        "primary": {"methods": {}},
        "companions": [],
        "constellation_classes": [],
        "surfaces": [],
    }

    for idx in range(stack_count):
        path = f"/api/bench/{idx}"
        openapi["paths"][path] = {
            "get": {
                "operationId": f"BenchmarkStack{idx}.list.GET.{idx:06x}",
                "responses": {"200": {"description": "ok"}},
            },
            "post": {
                "operationId": f"BenchmarkStack{idx}.create.POST.{idx:06x}",
                "requestBody": {"content": {"application/json": {"schema": {"type": "object"}}}},
                "responses": {"201": {"description": "created"}},
            },
        }

        model_id = f"benchmark:BenchmarkStack{idx}"
        route_base = path
        stack_catalog[model_id] = {
            "export_name": f"BenchmarkStack{idx}",
            "module": "benchmark",
            "primary_model_id": model_id,
            "model_ids": [model_id],
        }
        model_catalog[model_id] = {
            "name": f"BenchmarkStack{idx}",
            "module": "benchmark",
            "routes": {
                "list": {
                    "http_method": "GET",
                    "path": route_base,
                    "openapi_path": route_base,
                },
                "create": {
                    "http_method": "POST",
                    "path": route_base,
                    "openapi_path": route_base,
                },
            },
        }

    return manifest, openapi, router, model_catalog, stack_catalog


def _percentile_ms(samples: Iterable[float], percentile: float) -> float:
    values = sorted(samples)
    if not values:
        return 0.0
    if not 0.0 <= percentile <= 100.0:
        raise ValueError("percentile must be between 0 and 100")

    if len(values) == 1:
        return values[0]

    index = (len(values) - 1) * (percentile / 100.0)
    lower = int(index)
    upper = min(lower + 1, len(values) - 1)
    weight = index - lower
    return values[lower] * (1 - weight) + values[upper] * weight


def run_endpoint_map_generation_benchmark(
    *, stack_count: int = 220, repetitions: int = 11, base_url: str = "/api"
) -> Dict[str, float | int]:
    manifest, openapi, router, model_catalog, stack_catalog = _build_multi_verb_dataset(
        stack_count=stack_count
    )
    options = ClientGenerationOptions(
        base_url=base_url,
        emit_openapi_json=False,
        emit_router_json=False,
    )

    samples_ms: List[float] = []
    endpoint_counts: List[int] = []

    with tempfile.TemporaryDirectory() as root:
        output_root = Path(root)
        for attempt in range(repetitions):
            output_dir = output_root / f"run-{attempt}"
            output_dir.mkdir(parents=True, exist_ok=True)

            start = time.perf_counter()
            summary = generate_typescript(
                manifest,
                openapi=openapi,
                router=router,
                model_catalog=model_catalog,
                stack_catalog=stack_catalog,
                output_dir=output_dir,
                options=options,
            )
            elapsed_ms = (time.perf_counter() - start) * 1000.0

            samples_ms.append(elapsed_ms)
            endpoint_counts.append(int(summary["endpoint_count"]))

    # Drop first sample as warmup.
    samples = samples_ms[1:] if len(samples_ms) > 1 else samples_ms
    # Trim one low/high outlier to reduce filesystem jitter from temp artifact writes.
    if len(samples) >= 5:
        ordered = sorted(samples)
        samples = ordered[1:-1]
    endpoint_count = max(endpoint_counts[1:]) if len(endpoint_counts) > 1 else endpoint_counts[0]

    p50 = _percentile_ms(samples, 50.0)
    p95 = _percentile_ms(samples, 95.0)
    return {
        "dataset_size": stack_count * 2,
        "p50_ms": round(p50, 3),
        "p95_ms": round(p95, 3),
        "endpoint_count": endpoint_count,
        "samples": repetitions,
    }


def test_endpoint_map_generation_scale_has_stable_p95():
    """Benchmark endpoint-map generation with same-path GET+POST per stack."""
    result = run_endpoint_map_generation_benchmark(stack_count=220, repetitions=11, base_url="/api")

    assert result["endpoint_count"] == result["dataset_size"]
    assert result["samples"] == 11
    assert result["p50_ms"] > 0.0
    assert result["p50_ms"] <= 250.0
    # Baseline from v8 hardening ledger is 25.137ms; allow wider spread for
    # shared/virtualized CI noise while still catching major regressions.
    assert result["p95_ms"] <= max(400.0, result["dataset_size"] * 0.75)
