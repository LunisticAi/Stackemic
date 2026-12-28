from __future__ import annotations

# Factory source bindings such as data, command, and source are injected by the metaclass.
# ruff: noqa: F821
from types import SimpleNamespace
from typing import Any

import pytest
from stackemic import (
    POST,
    Artefact,
    BaseModel,
    Factory,
    Stack,
)
from stackemic.core.context.endpoint import (
    EndpointContext,
    clear_current_endpoint_context,
    set_current_endpoint_context,
)
from stackemic.core.contracts.config import RouteOptions, RouteSpec, TypeInfo
from stackemic.core.factories.expand import expand_factory
from stackemic.vectors.model import Vector, VectorModel

# ---------------------------------------------------------------------------
# Artefact primitive tests
# ---------------------------------------------------------------------------


def test_artefact_creates_stack_compatible_class():
    class CmdArtefact(Artefact(BaseModel)):
        __tablename__ = "faw_compatible_commands"
        slug: str

        @POST("run")
        def run(self, args):
            return {"ok": True}

    config = CmdArtefact.get_config()
    routes = list(config.routes)
    assert any(r.method_name == "run" and r.owner == "CmdArtefact" for r in routes)


def test_artefact_carries_artefact_metadata():
    class CmdArtefact(Artefact(BaseModel)):
        __tablename__ = "faw_metadata_commands"
        slug: str

    meta = getattr(CmdArtefact, "__stackemic_artefact__", None)
    assert meta is not None
    assert "artefact_id" in meta
    assert meta["hotswap"] is False


def test_artefact_hotswap_default():
    CustomArtefact = Artefact(BaseModel, hotswap=True)

    meta = getattr(CustomArtefact, "__stackemic_artefact__", None)
    assert meta is not None
    assert meta["hotswap"] is True


def test_artefact_supports_class_keyword_hotswap():
    class Command(Artefact(BaseModel), hotswap=True):
        __tablename__ = "class_keyword_commands"
        slug: str

    meta = getattr(Command, "__stackemic_artefact__", None)
    assert meta is not None
    assert meta["hotswap"] is True
    assert meta["template_name"] == "Command"


def test_artefact_unique_ids():
    class A1(Artefact(BaseModel)):
        __tablename__ = "a1"

    class A2(Artefact(BaseModel)):
        __tablename__ = "a2"

    m1 = getattr(A1, "__stackemic_artefact__", None)
    m2 = getattr(A2, "__stackemic_artefact__", None)
    assert m1["artefact_id"] != m2["artefact_id"]


# ---------------------------------------------------------------------------
# where() direct class method tests
# ---------------------------------------------------------------------------


def test_where_is_direct_class_method():
    class CmdArtefact(Artefact(BaseModel)):
        __tablename__ = "faw_direct_commands"
        slug: str

    assert hasattr(CmdArtefact, "where")
    where_obj = CmdArtefact.where(slug="test")
    assert where_obj is not None


def test_where_requires_active_endpoint_context():
    class CmdArtefact(Artefact(BaseModel)):
        __tablename__ = "faw_context_commands"
        slug: str

    with pytest.raises(RuntimeError, match="active endpoint context"):
        CmdArtefact.where(slug="run").run(args={"x": 1})


def test_where_requires_bound_app():
    class CmdArtefact(Artefact(BaseModel)):
        __tablename__ = "faw_bound_app_commands"
        slug: str

    ctx = _make_context(app=None)
    set_current_endpoint_context(ctx)
    try:
        with pytest.raises(RuntimeError, match="bound app"):
            CmdArtefact.where(slug="run").run(args={"x": 1})
    finally:
        clear_current_endpoint_context()


def test_where_no_match_raises():
    class TargetArtefact(Artefact(BaseModel)):
        __tablename__ = "targets"
        slug: str

    art_meta = getattr(TargetArtefact, "__stackemic_artefact__", None)
    assert art_meta is not None

    mock_stack = type(
        "ExpandedTarget",
        (BaseModel,),
        {
            "__stackemic_factory__": {
                "factory": "TestFactory",
                "tag": None,
                "template": "TargetArtefact",
                "env": {"target": "build"},
            },
            "__stackemic_artefact__": {
                **art_meta,
                "factory_name": "TestFactory",
                "template_name": "TargetArtefact",
                "generated_fingerprint": "ExpandedTarget",
                "selector_values": {},
                "row_fields": [],
            },
        },
    )
    app = SimpleNamespace(_stacks=[mock_stack])
    ctx = _make_context(app=app)
    set_current_endpoint_context(ctx)
    try:
        with pytest.raises(RuntimeError, match="no generated artefact stack matching"):
            TargetArtefact.where(slug="nonexistent").run(args={"x": 1})
    finally:
        clear_current_endpoint_context()


def test_where_ambiguous_match_raises():
    class AmbiguousArtefact(Artefact(BaseModel)):
        __tablename__ = "ambiguous"
        slug: str

    art_meta = getattr(AmbiguousArtefact, "__stackemic_artefact__", None)
    identical_env = {"slug": "same"}

    stack_artefact_meta = {
        "selector_values": {"slug": "same"},
        "row_fields": [],
    }

    stack1 = type(
        "Stack1",
        (BaseModel,),
        {
            "__stackemic_factory__": {
                "factory": "TestFactory",
                "tag": None,
                "template": "AmbiguousArtefact",
                "env": identical_env,
            },
            "__stackemic_artefact__": {
                **art_meta,
                **stack_artefact_meta,
                "factory_name": "TestFactory",
                "template_name": "AmbiguousArtefact",
                "generated_fingerprint": "Stack1",
            },
        },
    )
    stack2 = type(
        "Stack2",
        (BaseModel,),
        {
            "__stackemic_factory__": {
                "factory": "TestFactory",
                "tag": None,
                "template": "AmbiguousArtefact",
                "env": identical_env,
            },
            "__stackemic_artefact__": {
                **art_meta,
                **stack_artefact_meta,
                "factory_name": "TestFactory",
                "template_name": "AmbiguousArtefact",
                "generated_fingerprint": "Stack2",
            },
        },
    )

    app = SimpleNamespace(_stacks=[stack1, stack2])
    ctx = _make_context(app=app)
    set_current_endpoint_context(ctx)
    try:
        with pytest.raises(RuntimeError, match="found 2 generated artefact stacks"):
            AmbiguousArtefact.where(slug="same").run(args={"x": 1})
    finally:
        clear_current_endpoint_context()


def test_where_resolves_and_dispatches_through_interface():
    class DispatchArtefact(Artefact(BaseModel)):
        __tablename__ = "dispatch_artefacts"
        slug: str

        @POST("run")
        def run(self, args):
            return {"ran": args, "slug": self.slug}

    art_meta = getattr(DispatchArtefact, "__stackemic_artefact__", None)

    class MockStack:
        slug = "run"
        __stackemic_factory__ = {
            "factory": "TestFactory",
            "tag": None,
            "template": "DispatchArtefact",
            "env": {"slug": "run"},
        }
        __stackemic_artefact__ = {
            **art_meta,
            "factory_name": "TestFactory",
            "template_name": "DispatchArtefact",
            "generated_fingerprint": "ExpandedDispatch",
            "selector_values": {"slug": "run"},
            "row_fields": [],
        }

        def __init__(self, **kwargs):
            pass

        def run(self, args):
            return {"ran": args, "slug": "run"}

    app = SimpleNamespace(_stacks=[MockStack])
    ctx = _make_context(app=app)
    set_current_endpoint_context(ctx)
    try:
        result = DispatchArtefact.where(slug="run").run(args={"x": 1})
        assert result == {"ran": {"x": 1}, "slug": "run"}
    finally:
        clear_current_endpoint_context()


def test_where_validates_filter_names_against_artefact_fields():
    class CmdArtefact(Artefact(BaseModel)):
        __tablename__ = "faw_filter_names_commands"
        slug: str
        status: str

    with pytest.raises(TypeError, match="not a field on"):
        CmdArtefact.where(nonexistent="x")

    where_obj = CmdArtefact.where(slug="build", status="active")
    assert where_obj is not None


def test_where_rejects_row_field_filters():
    class CommandArtefact(Artefact(BaseModel)):
        __tablename__ = "commands"
        slug: str
        status: str

    art_meta = getattr(CommandArtefact, "__stackemic_artefact__", None)
    stack = type(
        "ExpandedCommand",
        (BaseModel,),
        {
            "__stackemic_artefact__": {
                **art_meta,
                "factory_name": "TestFactory",
                "template_name": "CommandArtefact",
                "generated_fingerprint": "ExpandedCommand",
                "selector_values": {"slug": "build"},
                "row_fields": ["status"],
            },
            "run": lambda self, **kw: kw,
        },
    )

    ctx = _make_context(app=SimpleNamespace(_stacks=[stack]))
    set_current_endpoint_context(ctx)
    try:
        with pytest.raises(RuntimeError, match="persisted row data"):
            CommandArtefact.where(status="active").run()
    finally:
        clear_current_endpoint_context()


def test_where_raises_on_empty_stacks():
    class EmptyArtefact(Artefact(BaseModel)):
        __tablename__ = "faw_empty_stacks"

    ctx = _make_context(app=SimpleNamespace(_stacks=[]))
    set_current_endpoint_context(ctx)
    try:
        with pytest.raises(RuntimeError, match="no expanded stacks"):
            EmptyArtefact.where().run(args={})
    finally:
        clear_current_endpoint_context()


def test_where_no_matching_method():
    class MethodlessArtefact(Artefact(BaseModel)):
        __tablename__ = "methodless"
        slug: str

    art_meta = getattr(MethodlessArtefact, "__stackemic_artefact__", None)

    class MockMethodless:
        slug = "run"
        __stackemic_factory__ = {
            "factory": "TestFactory",
            "tag": None,
            "template": "MethodlessArtefact",
            "env": {"slug": "run"},
        }
        __stackemic_artefact__ = {
            **art_meta,
            "factory_name": "TestFactory",
            "template_name": "MethodlessArtefact",
            "generated_fingerprint": "ExpandedMethodless",
            "selector_values": {"slug": "run"},
            "row_fields": [],
        }

        def __init__(self, **kwargs):
            pass

    app = SimpleNamespace(_stacks=[MockMethodless])
    ctx = _make_context(app=app)
    set_current_endpoint_context(ctx)
    try:
        with pytest.raises(RuntimeError, match="no method"):
            MethodlessArtefact.where(slug="run").nonexistent(args={})
    finally:
        clear_current_endpoint_context()


def test_where_dispatches_to_correct_filtered_stack():
    class MultiArtefact(Artefact(BaseModel)):
        __tablename__ = "multi_artefacts"
        slug: str

    art_meta = getattr(MultiArtefact, "__stackemic_artefact__", None)

    stack_a = type(
        "StackA",
        (BaseModel,),
        {
            "__stackemic_factory__": {
                "factory": "TestFactory",
                "tag": None,
                "template": "MultiArtefact",
                "env": {"slug": "alpha"},
            },
            "__stackemic_artefact__": {
                **art_meta,
                "factory_name": "TestFactory",
                "template_name": "MultiArtefact",
                "generated_fingerprint": "StackA",
                "selector_values": {"slug": "alpha"},
                "row_fields": [],
            },
        },
    )
    stack_a.run = lambda ctx, **kw: {"slug": "alpha", **kw}

    stack_b = type(
        "StackB",
        (BaseModel,),
        {
            "__stackemic_factory__": {
                "factory": "TestFactory",
                "tag": None,
                "template": "MultiArtefact",
                "env": {"slug": "beta"},
            },
            "__stackemic_artefact__": {
                **art_meta,
                "factory_name": "TestFactory",
                "template_name": "MultiArtefact",
                "generated_fingerprint": "StackB",
                "selector_values": {"slug": "beta"},
                "row_fields": [],
            },
        },
    )
    stack_b.run = lambda ctx, **kw: {"slug": "beta", **kw}

    app = SimpleNamespace(_stacks=[stack_a, stack_b])
    ctx = _make_context(app=app)
    set_current_endpoint_context(ctx)
    try:
        result_a = MultiArtefact.where(slug="alpha").run(extra="ok")
        assert result_a["slug"] == "alpha"
        result_b = MultiArtefact.where(slug="beta").run(extra="ok")
        assert result_b["slug"] == "beta"
    finally:
        clear_current_endpoint_context()


# ---------------------------------------------------------------------------
# Factory integration tests
# ---------------------------------------------------------------------------


def test_artefact_class_importable_from_factory():
    class TestFactory(Factory):
        tag = "test"

        class Command(Artefact(BaseModel)):
            __tablename__ = "faw_importable_commands"
            slug: str

        def load(self):
            return SimpleNamespace(items=[])

    assert hasattr(TestFactory, "Command")
    meta = getattr(TestFactory.Command, "__stackemic_artefact__", None)
    assert meta is not None


def test_factory_expansion_enriches_artefact_metadata():
    class EnrichFactory(Factory):
        tag = "enrich"

        class Command(Artefact(BaseModel)):
            __name__ = "Command"
            __tablename__ = "enrich_commands"
            slug: str

            @POST("run")
            def run(self, args):
                return {"ok": True}

        def load(self):
            return SimpleNamespace(items=[])

    stacks = expand_factory(EnrichFactory).stacks
    assert len(stacks) == 1
    stack = stacks[0]
    art_meta = getattr(stack, "__stackemic_artefact__", None)
    assert art_meta is not None
    assert art_meta["factory_name"] == "EnrichFactory"
    assert art_meta["template_name"] == "Command"
    assert art_meta["generated_fingerprint"] == "Command"


def test_factory_class_keyword_marks_generated_artefacts_hotswap():
    class HotFactory(Factory, hotswap=True):
        tag = "hot"

        def load(self):
            return SimpleNamespace(commands=[SimpleNamespace(name="Build", slug="build")])

        for command in data.commands:

            class Command(Artefact(BaseModel)):
                __name__ = f"{command.name}Command"
                __tablename__ = f"hot_{command.slug}_commands"
                slug: str

    stacks = expand_factory(HotFactory).stacks
    assert len(stacks) == 1
    generated = stacks[0]
    art_meta = getattr(generated, "__stackemic_artefact__", None)
    assert art_meta["hotswap"] is True
    assert generated.__stackemic_factory__["env"]["command"] == "build"


def test_factory_artefact_expands_and_behaves_as_stack():
    class SimpleFactory(Factory):
        tag = "simple"

        class Command(Artefact(BaseModel)):
            __name__ = "Command"
            __tablename__ = "simple_commands"
            slug: str

            @POST("run")
            def run(self, args):
                return {"ran": args}

        def load(self):
            return SimpleNamespace(items=[])

    stacks = expand_factory(SimpleFactory).stacks
    assert len(stacks) == 1
    stack = stacks[0]

    config = stack.get_config()
    routes = list(config.routes)
    assert any(r.method_name == "run" for r in routes)

    context = EndpointContext(
        app=None,
        request=None,
        route_spec=RouteSpec(
            id="",
            owner="Command",
            path="/run",
            http_method="POST",
            method_name="run",
        ),
    )
    set_current_endpoint_context(context)
    try:
        result = stack.run(args={"hello": "world"})
    finally:
        clear_current_endpoint_context()
    assert result == {"ran": {"hello": "world"}}


def test_factory_artefact_expands_with_factory_loop():
    class LoopFactory(Factory):
        tag = "loop"

        class Command(Artefact(BaseModel)):
            __name__ = "Command"
            __tablename__ = "loop_commands"
            slug: str

            @POST("run")
            def run(self, args):
                return {"command": "test", "args": args}

        for command in data.commands:

            class CmdRun(Stack(BaseModel)):
                __name__ = f"Cmd{command.slug}Run"

                @POST("go")
                def go(self) -> dict[str, bool]:
                    return {"ok": True}

        def load(self):
            return SimpleNamespace(
                commands=[
                    SimpleNamespace(slug="build"),
                    SimpleNamespace(slug="deploy"),
                    SimpleNamespace(slug="test"),
                ]
            )

    stacks = expand_factory(LoopFactory).stacks
    assert len(stacks) == 4

    artefact_stacks = [s for s in stacks if getattr(s, "__stackemic_artefact__", None) is not None]
    assert len(artefact_stacks) == 1

    run_stacks = [s for s in stacks if getattr(s, "__stackemic_artefact__", None) is None]
    assert len(run_stacks) == 3
    names = {s.__name__ for s in run_stacks}
    assert names == {"CmdbuildRun", "CmddeployRun", "CmdtestRun"}


# ---------------------------------------------------------------------------
# VectorModel artefacts
# ---------------------------------------------------------------------------


class ChunkVector(VectorModel):
    __tablename__ = "{main}_chunks"
    __source__ = "Document"
    __source_ids__ = ["document_id"]
    __vector__ = {"metric": "l2"}

    chunk_id: str
    text: str
    embedding: Vector[384]
    document_id: str


def test_artefact_vectormodel_subclass_is_valid():
    class Record(Artefact(ChunkVector)):
        pass

    assert issubclass(Record, ChunkVector)
    meta = Record.__stackemic_artefact__
    assert "artefact_id" in meta


def test_artefact_vectormodel_preserves_vector_attributes():
    class Record(Artefact(ChunkVector)):
        pass

    assert Record.get_embedding_field() == "embedding"
    assert Record.get_embedding_dimension() == 384
    assert Record.__tablename__ == "{main}_chunks"
    assert Record.__source__ == "Document"
    assert Record.__source_ids__ == ["document_id"]
    assert Record.__vector__ == {"metric": "l2"}


def test_factory_artefact_vectormodel_expansion():
    class VecFactory(Factory):
        tag = "vec"

        def load(self):
            return SimpleNamespace(
                sources=[
                    SimpleNamespace(name="Docs", slug="docs"),
                ]
            )

        for source in data.sources:

            class DocChunk(Artefact(ChunkVector)):
                __tablename__ = f"{source.slug}_chunks"

    stacks = expand_factory(VecFactory).stacks
    assert len(stacks) == 1
    stack = stacks[0]

    assert stack.get_embedding_field() == "embedding"
    assert stack.get_embedding_dimension() == 384
    assert stack.__tablename__ == "docs_chunks"
    assert stack.__source__ == "Document"
    assert stack.__source_ids__ == ["document_id"]
    assert stack.__vector__ == {"metric": "l2"}

    art_meta = stack.__stackemic_artefact__
    assert "artefact_id" in art_meta
    assert art_meta["factory_name"] == "VecFactory"
    assert art_meta["template_name"] == "DocChunk"
    assert art_meta["generated_fingerprint"] == "DocChunk"

    config = stack.get_config().to_dict()
    assert len(config["models"]) == 1
    model_spec = next(iter(config["models"].values()))
    assert model_spec["name"] == "DocChunk"
    assert model_spec["tablename"] == "docs_chunks"
    assert model_spec["vector"] == {
        "metric": "l2",
        "source": "Document",
        "tablename": "docs_chunks",
        "embedding": {"field": "embedding", "dimension": 384},
        "source_ids": ["document_id"],
    }
    stack_spec = next(iter(config["stacks"].values()))
    assert stack_spec["primary"] == "DocChunk"
    assert stack_spec["models"] == ["DocChunk"]


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _make_context(app: Any) -> EndpointContext:
    spec = RouteSpec(
        id="test",
        owner="test",
        path="/test",
        http_method="GET",
        method_name="test",
        handler=lambda: None,
        type_info=TypeInfo(),
        options=RouteOptions(),
    )
    return EndpointContext(app=app, request=None, route_spec=spec)


def test_catalog_discard_removes_one_generated_stack():
    from stackemic.runtime.codegen.artifacts.catalog import ArtefactCatalog

    class TemplateA:
        pass

    class TemplateB:
        pass

    class FirstA:
        pass

    class SecondA:
        pass

    class OnlyB:
        pass

    catalog = ArtefactCatalog()
    catalog.register(TemplateA, FirstA)
    catalog.register(TemplateA, SecondA)
    catalog.register(TemplateB, OnlyB)

    catalog.discard(FirstA)
    assert catalog.resolve(TemplateA) == [SecondA]

    catalog.discard(OnlyB)
    assert catalog.resolve(TemplateB) == []
    assert catalog.resolve(TemplateA) == [SecondA]

    catalog.discard(FirstA)
    assert catalog.resolve(TemplateA) == [SecondA]
