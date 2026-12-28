from functools import wraps

import pytest
import stackemic
from stackemic import GET, POST, BaseModel, Stack


@pytest.mark.parametrize("outer", [True, False])
@pytest.mark.parametrize("kind", ["sync", "async", "generator", "async_generator"])
@pytest.mark.parametrize("base", [BaseModel, Stack(BaseModel)])
def test_stream_preserves_callable_contract_in_both_orders(outer, kind, base):
    def sync(self) -> str:
        return "value"

    async def asynchronous(self) -> str:
        return "value"

    def generator(self):
        yield "value"

    async def async_generator(self):
        yield "value"

    handler = {
        "sync": sync,
        "async": asynchronous,
        "generator": generator,
        "async_generator": async_generator,
    }[kind]

    # A regular wrapper must not hide the authored async definition.
    @wraps(handler)
    def wrapped(*args, **kwargs):
        return handler(*args, **kwargs)

    stream = stackemic.STREAM
    endpoint = stream(POST("events")(wrapped)) if outer else POST("events")(stream(wrapped))
    model = type("Events", (base,), {"events": endpoint})
    config = model.get_config()
    if not isinstance(config, dict):
        assert len(config.routes) == 1
        route = config.routes[0]
        assert route.http_method == "POST"
        assert route.stream is True
        assert route.options.is_async is (kind in {"async", "async_generator"})
        return
    spec = config["http_methods"]["events"]
    assert spec["http_method"] == "POST"
    assert spec["route"] == "events"
    assert spec["stream"] is True
    assert spec["is_async"] is (kind in {"async", "async_generator"})
    assert len(model.get_config()["http_methods"]) == 1


@pytest.mark.parametrize("option", ["stream", "is_async"])
@pytest.mark.parametrize("value", [True, False])
def test_http_decorators_reject_removed_flags(option, value):
    with pytest.raises(TypeError, match=option):
        GET(**{option: value})


@pytest.mark.parametrize("outer", [True, False])
def test_stream_rejects_idempotency_in_both_orders(outer):
    def handler(self):
        yield "value"

    stream = stackemic.STREAM
    with pytest.raises(ValueError, match="idempotency.*stream"):
        if outer:
            stream(POST(idempotency=True)(handler))
        else:
            POST(idempotency=True)(stream(handler))


def test_async_root_verb_metadata_comes_from_definition():
    class Events(BaseModel):
        async def get(self) -> str:
            return "value"

    assert Events.get_config()["http_methods"]["get"]["is_async"] is True


@pytest.mark.parametrize("base", [BaseModel, Stack(BaseModel)])
def test_stream_requires_http_decorator(base):
    with pytest.raises(TypeError, match="STREAM.*HTTP"):

        class Events(base):
            @stackemic.STREAM
            def get(self):
                yield "value"


@pytest.mark.parametrize("kind", ["job", "watch", "network"])
@pytest.mark.parametrize("outer", [True, False])
def test_stream_cannot_decorate_private_operations(kind, outer):
    async def handler(self):
        return "value"

    private = getattr(stackemic, kind)
    if kind == "watch":
        private = private("a.json")
    with pytest.raises(TypeError, match="STREAM"):
        if outer:
            stackemic.STREAM(private(handler))
        else:
            private(stackemic.STREAM(handler))


def test_wrapped_async_generator_does_not_use_sync_stream_worker():
    from stackemic.runtime.serve.execution.streaming import requires_stream_worker

    async def handler(self):
        yield "value"

    @wraps(handler)
    def wrapped(*args, **kwargs):
        return handler(*args, **kwargs)

    assert requires_stream_worker(wrapped) is False
