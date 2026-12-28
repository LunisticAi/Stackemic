from __future__ import annotations

import pytest
from stackemic.runtime.codegen.artifacts.client_generation.artifacts_contract import (
    assert_strict_artifact_v3,
)


def _valid_payload() -> dict:
    return {
        "version": 3,
        "generated_at": "2026-01-01T00:00:00Z",
        "application": {
            "id": "tests",
            "root": "/tmp/stackemic-tests",
        },
        "applications": {},
        "base_url": "/api",
        "endpoints": {},
        "stacks": {},
        "exports": {},
        "models": {},
        "schemas": {},
    }


def test_peer_routes_are_validated():
    payload = _valid_payload()
    payload["endpoints"] = {}
    payload["peer_routes"] = {}
    assert_strict_artifact_v3(payload)
    bad_values = [
        [],
        {"": {"kind": "call", "endpoint_id": "A.b"}},
        {"r": []},
        {"r": {"kind": "call"}},
        {"r": {"kind": "call", "endpoint_id": "A.b", "extra": 1}},
        {"r": {"kind": "other", "endpoint_id": "A.b"}},
        {"r": {"kind": "call", "endpoint_id": "A.missing"}},
        {"r": {"kind": "call", "endpoint_id": ""}},
    ]
    for value in bad_values:
        candidate = _identity_payload()
        candidate["peer_routes"] = value
        with pytest.raises(ValueError, match="(?i)peer"):
            assert_strict_artifact_v3(candidate)
    ok = _identity_payload()
    ok["peer_routes"] = {"r": {"kind": "call", "endpoint_id": "Health.check"}}
    assert_strict_artifact_v3(ok)


def _identity_payload() -> dict:
    payload = _valid_payload()
    payload["models"] = {
        "demo.models:Health": {
            "module": "demo.models",
            "name": "Health",
            "routes": {
                "check": {
                    "route": "check",
                }
            },
        }
    }
    payload["endpoints"] = {
        "Health.check": {
            "id": "Health.check",
            "method": "GET",
            "path": "/health",
            "path_params": [],
            "query_params": [],
            "request_required": False,
            "request_schema": None,
            "response_transport": "json",
            "stream_item_schema": None,
            "options": {"stream": False},
            "related_methods": [
                {
                    "model_id": "demo.models:Health",
                    "method_name": "check",
                }
            ],
        }
    }
    payload["stacks"] = {
        "demo.models:Health": {
            "export_name": "HealthStack",
            "model_name": "Health",
            "module": "demo.models",
            "primary_model_id": "demo.models:Health",
            "model_ids": ["demo.models:Health"],
            "constellation_ids": [],
            "surface_ids": [],
            "endpoint_ids": ["Health.check"],
            "methods": {
                "check": {
                    "endpoint_id": "Health.check",
                    "http_method": "GET",
                    "path": "/health",
                    "path_params": [],
                    "query_params": [],
                    "has_body": False,
                }
            },
        }
    }
    payload["exports"] = {"HealthStack": "demo.models:Health"}
    return payload


def test_assert_strict_artifact_v3_accepts_valid_payload() -> None:
    assert_strict_artifact_v3(_valid_payload())


def test_assert_strict_artifact_v3_accepts_opaque_versioned_client_surface() -> None:
    payload = _identity_payload()
    payload["client_surfaces"] = {
        "webmcp": {
            "version": 1,
            "surfaces": {
                "default": {
                    "tools": [
                        {
                            "endpoint_id": "Health.check",
                            "name": "Health.check",
                            "title": None,
                            "description": "Invoke Health.check.",
                        }
                    ]
                }
            },
        }
    }
    assert_strict_artifact_v3(payload)


def test_assert_strict_artifact_v3_rejects_missing_authored_route() -> None:
    payload = _identity_payload()
    del payload["models"]["demo.models:Health"]["routes"]["check"]["route"]

    with pytest.raises(ValueError, match="missing authored route"):
        assert_strict_artifact_v3(payload)


def test_assert_strict_artifact_v3_rejects_missing_required_key() -> None:
    with pytest.raises(ValueError, match="Missing schemas"):
        assert_strict_artifact_v3(
            {
                "version": 3,
                "generated_at": "...",
                "application": {
                    "id": "tests",
                    "root": "/tmp/stackemic-tests",
                },
                "applications": {},
                "base_url": "/api",
            }
        )


def test_assert_strict_artifact_v3_rejects_wrong_version() -> None:
    payload = _valid_payload()
    payload["version"] = 1

    with pytest.raises(ValueError, match="Unsupported artifact version"):
        assert_strict_artifact_v3(payload)


def test_assert_strict_artifact_v3_rejects_wrong_required_dict_type() -> None:
    payload = _valid_payload()
    payload["endpoints"] = []

    with pytest.raises(ValueError, match="Missing endpoints"):
        assert_strict_artifact_v3(payload)


def test_assert_strict_artifact_v3_rejects_missing_base_url() -> None:
    payload = _valid_payload()
    payload["base_url"] = None

    with pytest.raises(ValueError, match="Missing base_url"):
        assert_strict_artifact_v3(payload)


def test_assert_strict_artifact_v3_rejects_missing_application_identity() -> None:
    payload = _valid_payload()
    del payload["application"]

    with pytest.raises(ValueError, match="Missing application"):
        assert_strict_artifact_v3(payload)


def test_assert_strict_artifact_v3_rejects_missing_applications_registry() -> None:
    payload = _valid_payload()
    del payload["applications"]

    with pytest.raises(ValueError, match="Missing applications"):
        assert_strict_artifact_v3(payload)


def test_assert_strict_artifact_v3_rejects_invalid_applications_registry_type() -> None:
    payload = _valid_payload()
    payload["applications"] = []

    with pytest.raises(ValueError, match="Invalid applications: expected object"):
        assert_strict_artifact_v3(payload)


def test_assert_strict_artifact_v3_rejects_invalid_application_identity() -> None:
    payload = _valid_payload()
    payload["application"] = {"id": "", "root": ""}

    with pytest.raises(ValueError, match="Invalid application"):
        assert_strict_artifact_v3(payload)


def test_assert_strict_artifact_v3_rejects_incomplete_preserved_application() -> None:
    payload = _valid_payload()
    payload["applications"] = {
        "billing": {
            "mode": "preserve",
            "mount_path": "/apps/billing",
            "project_key": "billing-project",
            "source_project_key": "billing-project",
        }
    }

    with pytest.raises(ValueError, match="missing artifacts"):
        assert_strict_artifact_v3(payload)


def test_assert_strict_artifact_v3_rejects_overlapping_transport_fields() -> None:
    payload = _valid_payload()
    payload["endpoints"] = {
        "Search.search": {
            "id": "Search.search",
            "method": "POST",
            "path": "/runs/{run_id}/search",
            "path_params": ["run_id"],
            "query_params": ["payload"],
            "request_required": True,
            "request_schema": {
                "type": "object",
                "properties": {"payload": {"type": "object"}},
                "required": ["payload"],
            },
            "response_transport": "json",
            "stream_item_schema": None,
            "options": {"stream": False},
            "related_methods": [],
        }
    }

    with pytest.raises(
        ValueError,
        match="Endpoint parameter appears in multiple transport locations",
    ):
        assert_strict_artifact_v3(payload)


def test_assert_strict_artifact_v3_accepts_path_only_post_without_body_schema() -> None:
    payload = _identity_payload()
    endpoint = payload["endpoints"]["Health.check"]
    endpoint.update(
        {
            "method": "POST",
            "path": "/health/{check_id}",
            "path_params": ["check_id"],
            "request_schema": None,
        }
    )
    method = payload["stacks"]["demo.models:Health"]["methods"]["check"]
    method.update(
        {
            "http_method": "POST",
            "path": "/health/{check_id}",
            "path_params": ["check_id"],
            "request_schema": {
                "type": "object",
                "properties": {"check_id": {"type": "string"}},
                "required": ["check_id"],
            },
        }
    )
    payload["models"]["demo.models:Health"]["routes"]["check"]["route"] = "check"

    assert_strict_artifact_v3(payload)


@pytest.mark.parametrize(
    "autostart",
    ["worker", [], [""], ["worker", "worker"]],
)
def test_assert_strict_artifact_v3_rejects_invalid_autostart(autostart: object) -> None:
    payload = _identity_payload()
    payload["endpoints"]["Health.check"]["options"]["autostart"] = autostart

    with pytest.raises(ValueError, match="autostart"):
        assert_strict_artifact_v3(payload)


@pytest.mark.parametrize(
    "idempotency",
    [
        True,
        {},
        {"enabled": False, "scope": "application"},
        {"enabled": True, "scope": "application"},
        {"enabled": True, "scope": "unknown"},
        {"enabled": True, "scope": "application", "ttl_seconds": 0},
        {"enabled": True, "scope": "application", "ttl_seconds": float("inf")},
    ],
)
def test_assert_strict_artifact_v3_rejects_invalid_idempotency(
    idempotency: object,
) -> None:
    payload = _identity_payload()
    payload["endpoints"]["Health.check"]["options"]["idempotency"] = idempotency

    with pytest.raises(ValueError, match="idempotency"):
        assert_strict_artifact_v3(payload)


def test_assert_strict_artifact_v3_rejects_stream_idempotency() -> None:
    payload = _identity_payload()
    endpoint = payload["endpoints"]["Health.check"]
    endpoint["method"] = "POST"
    endpoint["response_transport"] = "sse"
    endpoint["stream_item_schema"] = {"type": "string"}
    endpoint["options"] = {
        "stream": True,
        "idempotency": {"enabled": True, "scope": "application"},
    }
    payload["stacks"]["demo.models:Health"]["methods"]["check"]["http_method"] = "POST"

    with pytest.raises(ValueError, match="Streaming endpoint cannot enable idempotency"):
        assert_strict_artifact_v3(payload)


def test_assert_strict_artifact_v3_rejects_stack_method_transport_mismatch() -> None:
    payload = _valid_payload()
    payload["models"] = {
        "demo.models:Search": {
            "module": "demo.models",
            "name": "Search",
        }
    }
    payload["endpoints"] = {
        "Search.search": {
            "id": "Search.search",
            "method": "POST",
            "path": "/runs/{run_id}/search",
            "path_params": ["run_id"],
            "query_params": [],
            "request_required": True,
            "request_schema": {
                "type": "object",
                "properties": {"payload": {"type": "object"}},
                "required": ["payload"],
            },
            "response_transport": "json",
            "stream_item_schema": None,
            "options": {"stream": False},
            "related_methods": [],
        }
    }
    payload["stacks"] = {
        "demo.models:Search": {
            "export_name": "SearchStack",
            "model_name": "Search",
            "module": "demo.models",
            "primary_model_id": "demo.models:Search",
            "model_ids": ["demo.models:Search"],
            "constellation_ids": [],
            "surface_ids": [],
            "endpoint_ids": ["Search.search"],
            "methods": {
                "search": {
                    "endpoint_id": "Search.search",
                    "path_params": ["run_id"],
                    "query_params": ["filter"],
                    "has_body": True,
                    "request_required": True,
                    "request_schema": payload["endpoints"]["Search.search"]["request_schema"],
                }
            },
        }
    }
    payload["exports"] = {"SearchStack": "demo.models:Search"}

    with pytest.raises(
        ValueError,
        match="Stack method transport metadata does not match endpoint",
    ):
        assert_strict_artifact_v3(payload)


def test_assert_strict_artifact_v3_rejects_missing_response_transport() -> None:
    payload = _valid_payload()
    payload["endpoints"] = {
        "Health.check": {
            "id": "Health.check",
            "method": "GET",
            "path": "/health",
            "path_params": [],
            "query_params": [],
            "request_required": False,
            "request_schema": None,
            "stream_item_schema": None,
            "options": {"stream": False},
            "related_methods": [],
        }
    }

    with pytest.raises(ValueError, match="response_transport"):
        assert_strict_artifact_v3(payload)


@pytest.mark.parametrize(
    ("response_transport", "stream", "stream_item_schema"),
    [
        ("sse", False, {"type": "string"}),
        ("json", True, {"type": "string"}),
        ("sse", True, None),
        ("json", False, {"type": "string"}),
    ],
)
def test_assert_strict_artifact_v3_rejects_stream_contract_mismatches(
    response_transport: str,
    stream: bool,
    stream_item_schema: dict | None,
) -> None:
    payload = _valid_payload()
    payload["endpoints"] = {
        "Events.watch": {
            "id": "Events.watch",
            "method": "GET",
            "path": "/events",
            "path_params": [],
            "query_params": [],
            "request_required": False,
            "request_schema": None,
            "response_transport": response_transport,
            "stream_item_schema": stream_item_schema,
            "options": {"stream": stream},
            "related_methods": [],
        }
    }

    with pytest.raises(ValueError, match="stream"):
        assert_strict_artifact_v3(payload)


def test_assert_strict_artifact_v3_rejects_model_identity_mismatch() -> None:
    payload = _identity_payload()
    payload["models"]["other.models:Health"] = payload["models"].pop("demo.models:Health")

    with pytest.raises(ValueError, match="Model identity contradicts key"):
        assert_strict_artifact_v3(payload)


def test_assert_strict_artifact_v3_rejects_incomplete_stack_identity() -> None:
    payload = _identity_payload()
    del payload["stacks"]["demo.models:Health"]["primary_model_id"]

    with pytest.raises(ValueError, match="Stack missing primary_model_id"):
        assert_strict_artifact_v3(payload)


def test_assert_strict_artifact_v3_rejects_unknown_export_target() -> None:
    payload = _identity_payload()
    payload["exports"]["HealthStack"] = "demo.models:Missing"

    with pytest.raises(ValueError, match="Export references unknown stack"):
        assert_strict_artifact_v3(payload)


def test_assert_strict_artifact_v3_rejects_endpoint_identity_mismatch() -> None:
    payload = _identity_payload()
    payload["endpoints"]["Health.check"]["id"] = "Health.other"

    with pytest.raises(ValueError, match="Endpoint identity contradicts key"):
        assert_strict_artifact_v3(payload)


@pytest.mark.parametrize(
    "field",
    [
        "export_name",
        "model_name",
        "module",
        "primary_model_id",
        "model_ids",
        "constellation_ids",
        "surface_ids",
        "endpoint_ids",
    ],
)
def test_assert_strict_artifact_v3_rejects_missing_stack_identity_field(
    field: str,
) -> None:
    payload = _identity_payload()
    del payload["stacks"]["demo.models:Health"][field]

    with pytest.raises(ValueError, match=f"Stack missing {field}"):
        assert_strict_artifact_v3(payload)


def test_assert_strict_artifact_v3_rejects_stack_for_unknown_model() -> None:
    payload = _identity_payload()
    stack = payload["stacks"].pop("demo.models:Health")
    payload["stacks"]["demo.models:Missing"] = stack
    payload["exports"]["HealthStack"] = "demo.models:Missing"

    with pytest.raises(ValueError, match="Stack identity references unknown model"):
        assert_strict_artifact_v3(payload)


def test_assert_strict_artifact_v3_rejects_primary_model_outside_model_ids() -> None:
    payload = _identity_payload()
    payload["stacks"]["demo.models:Health"]["model_ids"] = []

    with pytest.raises(ValueError, match="primary_model_id is not included in model_ids"):
        assert_strict_artifact_v3(payload)


def test_assert_strict_artifact_v3_rejects_unknown_stack_model_reference() -> None:
    payload = _identity_payload()
    payload["stacks"]["demo.models:Health"]["model_ids"].append("demo.models:Missing")

    with pytest.raises(ValueError, match="Stack references unknown model"):
        assert_strict_artifact_v3(payload)


@pytest.mark.parametrize(
    "endpoint_ids",
    [
        [],
        ["Health.check", "Health.missing"],
        ["Health.check", "Health.check"],
    ],
)
def test_assert_strict_artifact_v3_rejects_inexact_stack_endpoint_ids(
    endpoint_ids: list[str],
) -> None:
    payload = _identity_payload()
    payload["stacks"]["demo.models:Health"]["endpoint_ids"] = endpoint_ids

    with pytest.raises(ValueError, match="Stack endpoint_ids do not match methods"):
        assert_strict_artifact_v3(payload)


def test_assert_strict_artifact_v3_rejects_missing_exact_export() -> None:
    payload = _identity_payload()
    payload["exports"] = {}

    with pytest.raises(ValueError, match="Exports do not exactly match stack identities"):
        assert_strict_artifact_v3(payload)


def test_assert_strict_artifact_v3_rejects_export_name_mismatch() -> None:
    payload = _identity_payload()
    payload["exports"] = {"HealthAlias": "demo.models:Health"}

    with pytest.raises(ValueError, match="Export name contradicts stack export_name"):
        assert_strict_artifact_v3(payload)


def test_assert_strict_artifact_v3_rejects_streaming_no_content_status() -> None:
    payload = _valid_payload()
    payload["endpoints"] = {
        "Events.watch": {
            "id": "Events.watch",
            "method": "GET",
            "path": "/events",
            "path_params": [],
            "query_params": [],
            "request_required": False,
            "request_schema": None,
            "response_transport": "sse",
            "stream_item_schema": {"type": "string"},
            "success_status": "204",
            "options": {"stream": True},
            "related_methods": [],
        }
    }

    with pytest.raises(ValueError, match="cannot use success status 204"):
        assert_strict_artifact_v3(payload)
