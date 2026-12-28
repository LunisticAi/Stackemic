from __future__ import annotations

import json
from pathlib import Path

import pytest
from stackemic.plugins.sdk.client_surfaces import ClientSurfaceContribution
from stackemic.runtime.codegen.artifacts.client_generation.generator import (
    ClientGenerationOptions,
    generate_typescript,
)


def _generate(output_dir, contributions, routes=()):
    result = generate_typescript(
        {"application": {"id": "generic-surface", "root": str(output_dir)}, "applications": {}},
        openapi=None,
        router=None,
        model_catalog={},
        output_dir=output_dir,
        options=ClientGenerationOptions(),
        client_surface_contributions=contributions,
        client_surface_routes=routes,
    )
    return json.loads(Path(result["artifacts"]).read_text())


def _contribution(project, validate=lambda payload, endpoints: None):
    return ClientSurfaceContribution(
        name="example",
        version=1,
        specs=("orders",),
        project=project,
        validate=validate,
    )


def test_generic_surface_receives_routes_and_is_validated_before_serialization(tmp_path):
    route = object()
    calls = []

    def project(context, specs):
        assert context.routes == (route,)
        assert context.endpoints == {}
        assert specs == ("orders",)
        calls.append("project")
        return {"version": 1, "value": "orders"}

    def validate(payload, endpoints):
        assert payload == {"version": 1, "value": "orders"}
        assert endpoints == {}
        calls.append("validate")

    payload = _generate(tmp_path, (_contribution(project, validate),), (route,))

    assert calls == ["project", "validate"]
    assert payload["client_surfaces"] == {"example": {"version": 1, "value": "orders"}}


def test_surface_semantics_change_artifact_etag(tmp_path):
    first = _generate(
        tmp_path, (_contribution(lambda context, specs: {"version": 1, "value": "a"}),)
    )
    second = _generate(
        tmp_path, (_contribution(lambda context, specs: {"version": 1, "value": "b"}),)
    )

    assert first["etag"] != second["etag"]


def test_failed_surface_validation_preserves_previous_artifact(tmp_path):
    _generate(tmp_path, ())
    before = {p.relative_to(tmp_path): p.read_bytes() for p in tmp_path.rglob("*") if p.is_file()}

    def reject(payload, endpoints):
        raise ValueError("example surface rejected")

    with pytest.raises(ValueError, match="example surface rejected"):
        _generate(tmp_path, (_contribution(lambda context, specs: {"version": 1}, reject),))

    after = {p.relative_to(tmp_path): p.read_bytes() for p in tmp_path.rglob("*") if p.is_file()}
    assert after == before


@pytest.mark.parametrize("value", [object(), float("nan"), float("inf")])
def test_non_json_surface_output_fails_before_writing(tmp_path, value):
    with pytest.raises((TypeError, ValueError)):
        _generate(tmp_path, (_contribution(lambda context, specs: {"version": 1, "value": value}),))

    assert not [p for p in tmp_path.rglob("*") if p.is_file()]


@pytest.mark.parametrize("payload", [None, {}, {"version": 0}, {"version": True}, {"version": "1"}])
def test_invalid_versioned_surface_envelope_fails_before_writing(tmp_path, payload):
    with pytest.raises((TypeError, ValueError)):
        _generate(tmp_path, (_contribution(lambda context, specs: payload),))

    assert not [p for p in tmp_path.rglob("*") if p.is_file()]


def test_cyclic_surface_output_reports_invalid_json_before_writing(tmp_path):
    payload = {"version": 1}
    payload["cycle"] = payload

    with pytest.raises((TypeError, ValueError)):
        _generate(tmp_path, (_contribution(lambda context, specs: payload),))

    assert not [p for p in tmp_path.rglob("*") if p.is_file()]


def test_shared_acyclic_surface_values_remain_valid_json(tmp_path):
    shared = {"name": "items"}
    payload = {"version": 1, "first": shared, "second": shared}

    result = _generate(tmp_path, (_contribution(lambda context, specs: payload),))

    assert result["client_surfaces"]["example"] == payload
