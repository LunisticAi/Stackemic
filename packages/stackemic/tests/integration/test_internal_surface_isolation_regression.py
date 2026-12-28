from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from stackemic import BaseModel, Stack, Stackemic
from stackemic.adapters.fastapi import FastAPIAdapter
from stackemic.adapters.starlette import StarletteAdapter
from stackemic.tooling.testing.helpers import LifespanTestClient as TestClient
from stackemic.tooling.testing.helpers import testing_database_for

pytestmark = pytest.mark.integration


class InternalSurfaceProbe(Stack(BaseModel)):
    pass


def _app(root: Path, adapter: Any, name: str, token: str, *, enabled: bool = True) -> Stackemic:
    root.mkdir()
    return Stackemic(
        name,
        stacks=[InternalSurfaceProbe],
        database=testing_database_for([InternalSurfaceProbe]),
        adapters=[adapter()],
        project_root=root,
        mode="dev",
        runtime_tools={
            "dev": {
                "health": enabled,
                "devtools": enabled,
                "loopback": False,
                "tokens": (token,),
            }
        },
    )


@pytest.mark.parametrize(
    "adapter", [StarletteAdapter, FastAPIAdapter], ids=["starlette", "fastapi"]
)
def test_internal_access_and_identity_remain_bound_to_each_app(
    tmp_path: Path, adapter: Any
) -> None:
    first = _app(tmp_path / "first", adapter, "first-app", "first-token")
    second = _app(tmp_path / "second", adapter, "second-app", "second-token")
    with TestClient(first.app) as first_client, TestClient(second.app) as second_client:
        for client, token, foreign_token, name in (
            (first_client, "first-token", "second-token", "first-app"),
            (second_client, "second-token", "first-token", "second-app"),
        ):
            response = client.get(
                "/_stackemic/health", headers={"Authorization": f"Bearer {token}"}
            )
            assert response.status_code == 200
            assert response.json()["name"] == name
            cache_directives = {
                part.strip() for part in response.headers["cache-control"].split(",")
            }
            assert {"no-store", "max-age=0"} <= cache_directives
            for path in ("health", "ready", "artifacts", "devtools/view", "runtime"):
                for headers in ({}, {"Authorization": f"Bearer {foreign_token}"}):
                    denied = client.get(f"/_stackemic/{path}", headers=headers)
                    assert denied.status_code == 403
                    assert denied.json()["detail"]["error"] == "runtime_tools_access_denied"


@pytest.mark.parametrize(
    "adapter", [StarletteAdapter, FastAPIAdapter], ids=["starlette", "fastapi"]
)
def test_disabled_internal_routes_stay_absent_even_with_valid_token(
    tmp_path: Path, adapter: Any
) -> None:
    app = _app(tmp_path / "disabled", adapter, "disabled-app", "valid-token", enabled=False)
    with TestClient(app.app) as client:
        for path in ("health", "ready", "artifacts", "devtools/view", "runtime"):
            response = client.get(
                f"/_stackemic/{path}", headers={"Authorization": "Bearer valid-token"}
            )
            assert response.status_code == 404
