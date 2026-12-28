"""A file change runs @watch methods only; an HTTP watcher= is a read handle."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from stackemic import GET, BaseModel, Stack, Stackemic, watch
from stackemic.tooling.testing.helpers import LifespanTestClient as TestClient
from stackemic.tooling.testing.helpers import testing_database_for

CALLS: list[tuple[str, object]] = []


class FeedNote(Stack(BaseModel)):
    __tablename__ = "watch_method_feed_notes"
    __route__ = "feed"

    @GET("current", watcher="feed.json")
    def current(self) -> dict:
        CALLS.append(("current", None))
        return dict(self.watcher.current)

    @watch("feed.json")
    def reload(self) -> None:
        CALLS.append(("reload", self.ctx.watcher_event.snapshot.current))


def _write(path: Path, value: dict) -> None:
    path.write_text(json.dumps(value), encoding="utf-8")


@pytest.mark.integration
def test_a_file_change_runs_the_watch_method_and_never_the_http_endpoint(tmp_path: Path) -> None:
    _write(tmp_path / "feed.json", {"count": 1})
    app = Stackemic(
        "watch-method-tests",
        stacks=[FeedNote],
        database=testing_database_for([FeedNote]),
        project_root=tmp_path,
        policy_defaults={"auth": {"enabled": False}},
    )
    CALLS.clear()

    with TestClient(app.app) as client:
        app._watcher_registry.poll_all()
        CALLS.clear()

        _write(tmp_path / "feed.json", {"count": 2})
        app._watcher_registry.poll_all()

        assert CALLS == [("reload", {"count": 2})]

        CALLS.clear()
        response = client.get("/feed/current")
        assert response.status_code == 200
        assert response.json() == {"count": 2}
        assert CALLS == [("current", None)]
