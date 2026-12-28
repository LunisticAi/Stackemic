from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from stackemic import GET, BaseModel, Stack, Stackemic
from stackemic.adapters.fastapi import FastAPIAdapter
from stackemic.adapters.starlette import StarletteAdapter
from stackemic.adapters.swagger import SwaggerAdapter
from stackemic.tooling.testing.helpers import LifespanTestClient as TestClient
from stackemic.tooling.testing.helpers import testing_database_for

pytestmark = pytest.mark.integration


class SwaggerServiceProbe(Stack(BaseModel)):
    @GET("ping")
    def ping(self) -> dict[str, bool]:
        return {"ok": True}


@pytest.mark.parametrize(
    "primary", [StarletteAdapter, FastAPIAdapter], ids=["starlette", "fastapi"]
)
def test_swagger_mount_uses_bound_runtime_artifacts_and_access_policy(
    tmp_path: Path, primary: Any
) -> None:
    app = Stackemic(
        "swagger-service-regression",
        stacks=[SwaggerServiceProbe],
        database=testing_database_for([SwaggerServiceProbe]),
        project_root=tmp_path,
        adapters=[primary(), SwaggerAdapter()],
        mode="dev",
        runtime_tools={"dev": {"devtools": True, "loopback": False, "tokens": ("docs-token",)}},
    )
    with TestClient(app.app) as client:
        denied = client.get("/_stackemic/swagger/openapi.json")
        assert denied.status_code == 403
        assert denied.json()["detail"]["error"] == "runtime_tools_access_denied"
        allowed = client.get(
            "/_stackemic/swagger/openapi.json",
            headers={"Authorization": "Bearer docs-token"},
        )
        assert allowed.status_code == 200, allowed.text
        document = allowed.json()
        assert document["openapi"].startswith("3.")
        assert any(
            path.endswith("/ping") and "get" in operations
            for path, operations in document["paths"].items()
        )
