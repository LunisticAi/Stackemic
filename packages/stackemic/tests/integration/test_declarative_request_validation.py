from __future__ import annotations

import json
from pathlib import Path
from typing import Annotated, Any

import pytest
from pydantic import BaseModel as PydanticModel
from pydantic import ConfigDict, Field

pytest.importorskip("stackemic.adapters.starlette")

from stackemic import GET, POST, BaseModel, Stack, Stackemic
from stackemic.adapters.starlette import StarletteAdapter
from stackemic.adapters.swagger import SwaggerAdapter
from stackemic.tooling.testing.helpers import LifespanTestClient as TestClient
from stackemic.tooling.testing.helpers import testing_database_for

from ._helpers import make_public_app

_HANDLER_CALLS: list[str] = []


class SearchPayload(PydanticModel):
    model_config = ConfigDict(extra="forbid")

    subjects: list[str] = Field(min_length=1, max_length=5)
    limit: int = Field(default=10, ge=1, le=100)
    threshold: float = Field(default=0.8, ge=0.0, le=1.0)


class SetupRevisionRef(PydanticModel):
    model_config = ConfigDict(extra="forbid")

    setup_id: str
    revision: int
    setup_sha256: str


class DeclarativeValidation(Stack(BaseModel)):
    __tablename__ = "declarative_request_validation"
    __route__ = "validation"

    @GET("facts")
    def list_facts(
        self,
        limit: Annotated[int, Field(ge=1, le=500)] = 50,
        offset: Annotated[int, Field(ge=0)] = 0,
    ) -> dict[str, int]:
        return {"limit": limit, "offset": offset}

    @GET("frames")
    def list_frames(
        self,
        ids: list[int] = [],
        tags: list[str] = [],
    ) -> dict[str, Any]:
        return {"ids": ids, "tags": tags}

    @GET("runs/{run_id}")
    def get_run(
        self,
        run_id: Annotated[int, Field(ge=1, le=500)],
    ) -> dict[str, Any]:
        return {
            "run_id": run_id,
            "run_id_is_int": isinstance(run_id, int),
        }

    @GET("runs/{run_id}/graph/topology")
    def graph_topology(
        self,
        run_id: str,
        setup: SetupRevisionRef,
    ) -> dict[str, Any]:
        _HANDLER_CALLS.append(run_id)
        return {
            "run_id": run_id,
            "setup": setup.model_dump(),
            "setup_is_model": isinstance(setup, SetupRevisionRef),
        }

    @POST("runs/{run_id}/search")
    def search_run(
        self,
        run_id: str,
        payload: SearchPayload,
    ) -> dict[str, Any]:
        _HANDLER_CALLS.append(run_id)
        return {
            "run_id": run_id,
            "payload": payload.model_dump(),
            "payload_is_model": isinstance(payload, SearchPayload),
        }


def _app(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[Stackemic, list[str]]:
    cache_root = tmp_path / "cache"
    cache_root.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("STACKEMIC_CACHE_DIR", str(cache_root))
    _HANDLER_CALLS.clear()
    app = make_public_app(
        "declarative-request-validation",
        stacks=[DeclarativeValidation],
        database=testing_database_for([DeclarativeValidation]),
        project_root=Path(__file__).resolve().parents[4],
        mode="dev",
        runtime_tools="dev",
        adapters=[StarletteAdapter(), SwaggerAdapter()],
    )
    return app, _HANDLER_CALLS


@pytest.mark.parametrize("limit", ["0", "501"])
def test_annotated_query_constraints_return_stable_422(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    limit: str,
) -> None:
    app, _ = _app(tmp_path, monkeypatch)

    with TestClient(app.app, base_url="http://127.0.0.1:9012") as client:
        response = client.get("/validation/facts", params={"limit": limit})

    assert response.status_code == 422
    detail = response.json()["detail"]
    assert detail["code"] == "request_validation_failed"
    assert detail["details"]["errors"][0]["field"] == "limit"


def test_valid_query_values_are_coerced_before_execution(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    app, _ = _app(tmp_path, monkeypatch)

    with TestClient(app.app, base_url="http://127.0.0.1:9012") as client:
        response = client.get(
            "/validation/facts",
            params={"limit": "25", "offset": "4"},
        )

    assert response.status_code == 200
    assert response.json() == {"limit": 25, "offset": 4}


@pytest.mark.parametrize(
    ("query", "expected"),
    [
        ("", {"ids": [], "tags": []}),
        ("?ids=1", {"ids": [1], "tags": []}),
        ("?ids=1&ids=2", {"ids": [1, 2], "tags": []}),
        ("?tags=a", {"ids": [], "tags": ["a"]}),
        ("?tags=a&tags=b", {"ids": [], "tags": ["a", "b"]}),
        ("?ids=3&tags=a", {"ids": [3], "tags": ["a"]}),
    ],
)
def test_list_query_accepts_one_or_many_values(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    query: str,
    expected: dict[str, list[Any]],
) -> None:
    app, _ = _app(tmp_path, monkeypatch)

    with TestClient(app.app, base_url="http://127.0.0.1:9012") as client:
        response = client.get(f"/validation/frames{query}")

    assert response.status_code == 200
    assert response.json() == expected


def test_list_query_client_params_send_one_value_as_a_list(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    app, _ = _app(tmp_path, monkeypatch)

    with TestClient(app.app, base_url="http://127.0.0.1:9012") as client:
        response = client.get("/validation/frames", params={"ids": [0]})

    assert response.status_code == 200
    assert response.json() == {"ids": [0], "tags": []}


@pytest.mark.parametrize("query", ["?ids=x", "?ids=1&ids=x"])
def test_list_query_reports_the_invalid_item(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    query: str,
) -> None:
    app, _ = _app(tmp_path, monkeypatch)

    with TestClient(app.app, base_url="http://127.0.0.1:9012") as client:
        response = client.get(f"/validation/frames{query}")

    assert response.status_code == 422
    detail = response.json()["detail"]
    assert detail["code"] == "request_validation_failed"
    [error] = detail["details"]["errors"]
    assert error["code"] == "int_parsing"
    assert error["field"].startswith("ids.")


@pytest.mark.parametrize("run_id", ["0", "501", "not-an-integer"])
def test_path_constraints_return_stable_422(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    run_id: str,
) -> None:
    app, _ = _app(tmp_path, monkeypatch)

    with TestClient(app.app, base_url="http://127.0.0.1:9012") as client:
        response = client.get(f"/validation/runs/{run_id}")

    assert response.status_code == 422
    detail = response.json()["detail"]
    assert detail["code"] == "request_validation_failed"
    assert detail["details"]["errors"][0]["field"] == "run_id"


def test_valid_path_value_is_coerced_before_execution(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    app, _ = _app(tmp_path, monkeypatch)

    with TestClient(app.app, base_url="http://127.0.0.1:9012") as client:
        response = client.get("/validation/runs/42")

    assert response.status_code == 200
    assert response.json() == {"run_id": 42, "run_id_is_int": True}


def test_get_accepts_required_pydantic_model_as_json_query_text(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    app, calls = _app(tmp_path, monkeypatch)
    setup = {
        "setup_id": "agno-local",
        "revision": 1,
        "setup_sha256": "0" * 64,
    }

    with TestClient(app.app, base_url="http://127.0.0.1:9012") as client:
        response = client.get(
            "/validation/runs/run-1/graph/topology",
            params={"setup": json.dumps(setup)},
        )

    assert response.status_code == 200
    assert response.json() == {
        "run_id": "run-1",
        "setup": setup,
        "setup_is_model": True,
    }
    assert calls == ["run-1"]


def test_get_structured_query_reports_missing_and_malformed_values(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    app, calls = _app(tmp_path, monkeypatch)

    with TestClient(app.app, base_url="http://127.0.0.1:9012") as client:
        missing = client.get("/validation/runs/run-1/graph/topology")
        malformed = client.get(
            "/validation/runs/run-1/graph/topology",
            params={"setup": "{not-json"},
        )

    assert missing.status_code == 422
    missing_detail = missing.json()["detail"]
    assert missing_detail["code"] == "missing_required_parameters"
    assert missing_detail["message"] == "Required request parameters are missing."
    assert missing_detail["details"] == {
        "errors": [{"code": "required", "message": "Field is required", "field": "setup"}]
    }
    assert malformed.status_code == 422
    assert malformed.json()["detail"]["code"] == "request_validation_failed"
    assert malformed.json()["detail"]["details"]["errors"][0]["field"] == "setup"
    assert calls == []


def test_get_structured_query_still_rejects_request_body(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    app, calls = _app(tmp_path, monkeypatch)

    with TestClient(app.app, base_url="http://127.0.0.1:9012") as client:
        response = client.request(
            "GET",
            "/validation/runs/run-1/graph/topology",
            json={
                "setup": {
                    "setup_id": "agno-local",
                    "revision": 1,
                    "setup_sha256": "0" * 64,
                }
            },
        )

    assert response.status_code == 422
    assert response.json()["detail"]["code"] == "body_not_allowed"
    assert calls == []


@pytest.mark.parametrize(
    "payload",
    [
        {"subjects": [], "limit": 10, "threshold": 0.8},
        {"subjects": ["Alice"], "limit": 0, "threshold": 0.8},
        {"subjects": ["Alice"], "limit": 10, "threshold": 1.1},
        {
            "subjects": ["Alice"],
            "limit": 10,
            "threshold": 0.8,
            "unexpected": True,
        },
    ],
)
def test_invalid_nested_payload_is_rejected_before_handler_execution(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    payload: dict[str, Any],
) -> None:
    app, calls = _app(tmp_path, monkeypatch)

    with TestClient(app.app, base_url="http://127.0.0.1:9012") as client:
        response = client.post(
            "/validation/runs/run-1/search",
            json={"payload": payload},
        )

    assert response.status_code == 422
    assert response.json()["detail"]["code"] == "request_validation_failed"
    assert calls == []


def test_missing_required_payload_is_rejected_before_handler_execution(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    app, calls = _app(tmp_path, monkeypatch)

    with TestClient(app.app, base_url="http://127.0.0.1:9012") as client:
        response = client.post(
            "/validation/runs/run-1/search",
            json={},
        )

    assert response.status_code == 422
    assert response.json()["detail"]["code"] == "missing_required_parameters"
    assert response.json()["detail"]["details"] == {
        "errors": [{"code": "required", "message": "Field is required", "field": "payload"}]
    }
    assert calls == []


def test_post_body_field_cannot_be_supplied_through_query(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    app, calls = _app(tmp_path, monkeypatch)

    with TestClient(app.app, base_url="http://127.0.0.1:9012") as client:
        response = client.post(
            "/validation/runs/run-1/search",
            params={"payload": '{"subjects":["Alice"]}'},
            json={},
        )

    assert response.status_code == 422
    detail = response.json()["detail"]
    assert detail["code"] == "request_transport_mismatch"
    assert detail["details"] == {
        "errors": [
            {
                "code": "wrong_location",
                "message": "Expected field in body, not query",
                "field": "payload",
            }
        ]
    }
    assert calls == []


def test_valid_nested_payload_reaches_handler_as_pydantic_model(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    app, calls = _app(tmp_path, monkeypatch)

    with TestClient(app.app, base_url="http://127.0.0.1:9012") as client:
        response = client.post(
            "/validation/runs/run-1/search",
            json={
                "payload": {
                    "subjects": ["Alice"],
                    "limit": 10,
                    "threshold": 0.8,
                }
            },
        )

    assert response.status_code == 201
    assert response.json() == {
        "run_id": "run-1",
        "payload": {
            "subjects": ["Alice"],
            "limit": 10,
            "threshold": 0.8,
        },
        "payload_is_model": True,
    }
    assert calls == ["run-1"]


def test_artifacts_and_devtools_preserve_transport_and_constraints(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    app, _ = _app(tmp_path, monkeypatch)

    with TestClient(app.app, base_url="http://127.0.0.1:9012") as client:
        artifacts_response = client.get("/_stackemic/artifacts")
        devtools_response = client.get("/_stackemic/devtools/view?fresh=true")
        openapi_response = client.get("/_stackemic/swagger/openapi.json")

    assert artifacts_response.status_code == 200
    artifacts = artifacts_response.json()
    search_endpoint = next(
        endpoint
        for endpoint in artifacts["endpoints"].values()
        if endpoint["method"] == "POST" and endpoint["path"] == "/validation/runs/{run_id}/search"
    )
    assert search_endpoint["path_params"] == ["run_id"]
    assert search_endpoint["query_params"] == []
    assert search_endpoint["request_required"] is True
    payload_schema = search_endpoint["request_schema"]["properties"]["payload"]
    assert payload_schema["additionalProperties"] is False
    assert payload_schema["required"] == ["subjects"]
    assert payload_schema["properties"]["limit"] == {
        "default": 10,
        "maximum": 100,
        "minimum": 1,
        "type": "integer",
    }

    facts_endpoint = next(
        endpoint
        for endpoint in artifacts["endpoints"].values()
        if endpoint["method"] == "GET" and endpoint["path"] == "/validation/facts"
    )
    assert facts_endpoint["path_params"] == []
    assert facts_endpoint["query_params"] == ["limit", "offset"]
    assert facts_endpoint["request_schema"] is None
    assert facts_endpoint["query_param_schemas"]["limit"] == {
        "default": 50,
        "maximum": 500,
        "minimum": 1,
        "type": "integer",
    }

    frames_endpoint = next(
        endpoint
        for endpoint in artifacts["endpoints"].values()
        if endpoint["method"] == "GET" and endpoint["path"] == "/validation/frames"
    )
    assert frames_endpoint["query_params"] == ["ids", "tags"]
    assert frames_endpoint["query_param_schemas"]["ids"]["type"] == "array"
    assert frames_endpoint["query_param_schemas"]["ids"]["items"] == {"type": "integer"}
    assert frames_endpoint["query_param_schemas"]["tags"]["type"] == "array"
    assert frames_endpoint["query_param_schemas"]["tags"]["items"] == {"type": "string"}

    topology_endpoint = next(
        endpoint
        for endpoint in artifacts["endpoints"].values()
        if endpoint["method"] == "GET"
        and endpoint["path"] == "/validation/runs/{run_id}/graph/topology"
    )
    assert topology_endpoint["query_params"] == ["setup"]
    assert topology_endpoint["request_schema"] is None
    assert topology_endpoint["query_param_schemas"]["setup"]["type"] == "object"

    assert openapi_response.status_code == 200
    topology_operation = openapi_response.json()["paths"][
        "/validation/runs/{run_id}/graph/topology"
    ]["get"]
    setup_parameter = next(
        parameter for parameter in topology_operation["parameters"] if parameter["name"] == "setup"
    )
    assert "schema" not in setup_parameter
    assert setup_parameter["content"]["application/json"]["schema"]["type"] == "object"
    assert "requestBody" not in topology_operation

    frames_operation = openapi_response.json()["paths"]["/validation/frames"]["get"]
    frames_parameters = {
        parameter["name"]: parameter for parameter in frames_operation["parameters"]
    }
    assert frames_parameters["ids"]["in"] == "query"
    assert frames_parameters["ids"]["schema"]["type"] == "array"
    assert frames_parameters["ids"]["schema"]["items"] == {"type": "integer"}
    assert frames_parameters["tags"]["schema"]["type"] == "array"
    assert frames_parameters["tags"]["schema"]["items"] == {"type": "string"}
    assert "content" not in frames_parameters["ids"]

    assert devtools_response.status_code == 200
    devtools = devtools_response.json()
    devtools_search = next(
        endpoint
        for endpoint in devtools["endpoints"].values()
        if endpoint["method"] == "POST" and endpoint["path"] == "/validation/runs/{run_id}/search"
    )
    devtools_payload = devtools_search["request_schema_resolved"]["properties"]["payload"]
    assert devtools_payload["properties"]["limit"]["minimum"] == 1
    assert devtools_payload["properties"]["limit"]["maximum"] == 100
