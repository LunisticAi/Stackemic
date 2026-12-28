"""The analyzer classifies authored methods into the same kinds the runtime uses."""

from pathlib import Path

from stackemic.tooling.analysis.method_kinds import is_context_method, method_kind
from stackemic.tooling.analysis.source_index import index_source

SOURCE = """
from functools import cached_property

from stackemic import BaseModel, GET, Stack, job, network, watch

def audited(fn):
    return fn

class Feed(Stack(BaseModel)):
    @GET("x")
    def read(self):
        return 1

    def get(self):
        return 1

    def helper(self):
        return 1

    @watch("a.json")
    def reload(self):
        return 1

    @job
    async def run(self):
        return 1

    @network
    async def consume(self):
        return 1

    @staticmethod
    def tool():
        return 1

    @property
    def label(self):
        return 1

    def _hidden(self):
        return 1

    @GET("y")
    @audited
    def audited_read(self):
        return 1

    @audited
    def audited_helper(self):
        return 1

    @GET("z")
    @staticmethod
    def static_read():
        return 1

    @cached_property
    def total(self):
        return 1
"""


def test_method_kinds_follow_the_decorators_and_names() -> None:
    index = index_source(Path("/tmp/kinds.py"), SOURCE)
    methods = {method.name: method for method in index.models[0].methods}

    kinds = {name: method_kind(method) for name, method in methods.items()}

    assert kinds == {
        "read": "http",
        "get": "http",
        "helper": "private",
        "reload": "watch",
        "run": "job",
        "consume": "network",
        "tool": None,
        "label": None,
        "_hidden": None,
        "audited_read": "http",
        "audited_helper": "private",
        "static_read": "http",
        "total": None,
    }
    assert {name: is_context_method(method) for name, method in methods.items()} == {
        name: kind is not None for name, kind in kinds.items()
    }
