from stackemic import GET, BaseModel, Stack
from stackemic.tooling.dev.inspect import inspect_model


class _Ping(Stack(BaseModel)):
    @GET("ping")
    def ping(self):
        return "ok"


def test_inspect_model():
    summary = inspect_model(_Ping)
    assert summary["name"] == "_Ping"
    methods = summary["methods"]
    assert any(m.get("name") == "ping" for m in methods)
