from collections.abc import AsyncIterator, Iterator
from functools import wraps

import pytest
from stackemic import GET, POST, STREAM, BaseModel, Session, Stack, Stream
from stackemic.tooling.testing.helpers import LifespanTestClient

from ._helpers import make_public_app


@pytest.mark.integration
@pytest.mark.parametrize("outer", [True, False])
@pytest.mark.parametrize("asynchronous", [True, False])
def test_stream_decorator_serves_authored_generator(outer, asynchronous):
    def synchronous(self, value: int) -> Iterator[dict[str, int]]:
        assert Stream.state == {}
        Stream["value"] = value
        yield {"value": Stream["value"]}
        Stream["value"] += 1
        yield {"value": Stream["value"]}

    async def asynchronous_handler(self, value: int) -> AsyncIterator[dict[str, int]]:
        assert Stream.state == {}
        Stream["value"] = value
        yield {"value": Stream["value"]}
        Stream["value"] += 1
        yield {"value": Stream["value"]}

    handler = asynchronous_handler if asynchronous else synchronous

    @wraps(handler)
    def wrapped(*args, **kwargs):
        return handler(*args, **kwargs)

    endpoint = STREAM(POST("events")(wrapped)) if outer else POST("events")(STREAM(wrapped))
    model = type("Events", (Stack(BaseModel),), {"events": endpoint})
    app = make_public_app("stream-decorator", stacks=[model])
    assert len(app.config.routes) == 1
    route = app.config.routes[0]
    assert route.options.is_async is asynchronous
    with LifespanTestClient(app.app, base_url="http://127.0.0.1:9013") as client:
        response = client.post(route.path, json={"value": 7})
        repeated = client.post(route.path, json={"value": 7})
        assert repeated.status_code == 200, repeated.text
    assert response.status_code == 200, response.text
    assert response.headers["content-type"].startswith("text/event-stream")
    assert '"value": 7' in response.text
    assert '"value": 8' in response.text


@pytest.mark.integration
def test_mutation_stream_commits_only_when_the_handler_commits():
    class StreamRow(BaseModel):
        __tablename__ = "stream_rows"

        label: str

    class Events(Stack(BaseModel)):
        __route__ = "events"

        @STREAM
        @POST("events")
        async def create(self) -> AsyncIterator[dict[str, int]]:
            Session.add(StreamRow(label="first"))
            await Session.acommit()
            yield {"value": 1}
            Session.add(StreamRow(label="second"))
            yield {"value": 2}

        @GET
        def persisted_labels(self) -> list[str]:
            return [row.label for row in Session.query(StreamRow).order_by(StreamRow.label).all()]

    app = make_public_app("stream-commit", stacks=[Stack(StreamRow), Events])
    create_route = next(route for route in app.config.routes if route.method_name == "create")
    labels_route = next(
        route for route in app.config.routes if route.method_name == "persisted_labels"
    )
    with LifespanTestClient(app.app, base_url="http://127.0.0.1:9014") as client:
        response = client.post(create_route.path, json={})
        assert response.status_code == 200, response.text
        labels = client.get(labels_route.path)

    assert labels.status_code == 200, labels.text
    assert labels.json() == ["first"]
