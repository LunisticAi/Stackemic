"""Ordinary HTTP root verbs and explicit endpoint options."""

import pytest
from stackemic import POST, BaseModel, Stack, job
from stackemic.core.contracts.commit import CommitPolicy


@pytest.mark.parametrize("method", ["get", "post", "put", "patch", "delete"])
@pytest.mark.parametrize("base", [BaseModel, Stack(BaseModel)])
def test_http_root_verb_inference(method, base):
    def handler(self):
        return "ok"

    handler.__name__ = method
    model = type("Root", (base,), {method: handler})
    stack = model if base is not BaseModel else Stack(model)
    routes = stack.get_config().routes
    assert len(routes) == 1
    route = routes[0]
    assert route.method_name == method
    assert route.http_method == method.upper()
    assert route.path == "/root"
    assert route.interfaces == {}
    assert route.handler(None) == "ok"


def test_explicit_route_and_options_override_root_convention():
    class OverriddenRoot(Stack(BaseModel)):
        @POST("create")
        def get(self):
            return "ok"

    route = OverriddenRoot.get_config().routes[0]
    assert route.path == "/overriddenroot/create"
    assert route.http_method == "POST"
    assert route.commit_policy is CommitPolicy.COMMIT_ON_SUCCESS
    assert route.interfaces == {}


def test_a_job_decorator_on_a_root_verb_name_raises():
    with pytest.raises(TypeError, match="reserved route name"):

        class PrivateRoot(Stack(BaseModel)):
            @job
            async def get(self):
                return "private"
