# ruff: noqa: F821
"""A generated class keeps every attribute that the author wrote on its template."""

from functools import cached_property
from types import SimpleNamespace

import pytest
from sqlalchemy import CheckConstraint, UniqueConstraint
from stackemic import GET, POST, Artefact, BaseModel, Factory, Folder, Stack, Stackemic, job, watch
from stackemic.adapters.starlette import StarletteAdapter
from stackemic.core.factories import FactoryData, FactoryExpansionError, expand_factory
from stackemic.core.identity.tenancy import tenant_key_for
from stackemic.databases import SQLite
from stackemic.vectors import Vector, VectorModel
from starlette.testclient import TestClient


def _sources(*slugs: str) -> SimpleNamespace:
    return SimpleNamespace(
        sources=[
            SimpleNamespace(slug=slug, kinds=[SimpleNamespace(slug="a"), SimpleNamespace(slug="b")])
            for slug in slugs
        ]
    )


def _expand(factory: type[Factory], *slugs: str) -> tuple[type, ...]:
    return expand_factory(
        factory, supplied=FactoryData(_sources(*(slugs or ("docs", "code"))))
    ).stacks


def _paths(stack: type) -> set[str]:
    return {route.path for route in stack.get_config().routes}


class RouteFactory(Factory):
    class FixedArtefact(Artefact(BaseModel)):
        __route__ = "custom-artefact"

        @GET("ping", auth=False)
        def ping(self) -> dict:
            return {"from": "artefact"}

    class FixedStack(Stack(BaseModel)):
        __route__ = "custom-stack"

        @GET("ping", auth=False)
        def ping(self) -> dict:
            return {"from": "stack"}

    for source in data.sources:

        class Captured(Stack(BaseModel)):
            __name__ = f"Captured{source.slug.title}"
            __route__ = f"sources/{source.slug}"

            @GET("ping", auth=False)
            def ping(self) -> dict:
                return {"from": source.slug}


def _route_sources() -> SimpleNamespace:
    slug = type("Slug", (str,), {"title": property(lambda self: str.title(self))})
    return SimpleNamespace(sources=[SimpleNamespace(slug=slug(name)) for name in ("docs", "code")])


def test_route_is_served_for_both_forms_and_for_captured_values(tmp_path):
    class App(RouteFactory):
        def load(self):
            return _route_sources()

    App.__stackemic_factory_templates__ = RouteFactory.__stackemic_factory_templates__
    app = Stackemic(
        "routes",
        adapters=[StarletteAdapter()],
        factories=[App],
        database=SQLite(str(tmp_path / "routes.db")),
        mode="dev",
        schema_management={"mode": "bootstrap"},
    )
    with TestClient(app.app) as client:
        assert client.get("/custom-artefact/ping").json() == {"from": "artefact"}
        assert client.get("/custom-stack/ping").json() == {"from": "stack"}
        assert client.get("/sources/docs/ping").json() == {"from": "docs"}
        assert client.get("/sources/code/ping").json() == {"from": "code"}


def test_class_metadata_is_rendered_and_kept():
    class Metadata(Factory):
        for source in data.sources:

            class Records(Stack(BaseModel)):
                __name__ = f"Records_{source.slug}"
                __doc__ = f"Records of {source.slug}."
                __tablename__ = f"{source.slug}_metadata_records"
                __tenant_key__ = "org"
                __rate_limit__ = "5/minute"
                __auth__ = {"permissions": [f"{source.slug}.read"]}
                __indexes__ = [{"fields": ["org"], "name": f"ix_{source.slug}_org"}]
                __constraints__ = [
                    UniqueConstraint("org", "number", name=f"uq_{source.slug}_number"),
                    CheckConstraint(f"org <> '{source.slug}'", name=f"ck_{source.slug}_org"),
                ]
                LIMIT = 5
                LABEL = source.slug
                FOLDER = Folder(f"{source.slug}/inbox")

                org: str
                number: int = 3

                @GET("x")
                def x(self) -> dict:
                    return {}

    docs, code = _expand(Metadata)

    assert (docs.__doc__, code.__doc__) == ("Records of docs.", "Records of code.")
    assert tenant_key_for(docs) == "org"
    assert docs.__rate_limit__ == "5/minute"
    assert docs.__auth__ == {"permissions": ["docs.read"]}
    assert (docs.LIMIT, docs.LABEL, code.LABEL) == (5, "docs", "code")
    assert docs.FOLDER == Folder("docs/inbox")
    for slug, stack in (("docs", docs), ("code", code)):
        names = {str(item.name) for item in stack.__table__.constraints}
        assert {f"uq_{slug}_number", f"ck_{slug}_org"} <= names
        assert {index.name for index in stack.__table__.indexes} == {f"ix_{slug}_org"}
        [check] = [c for c in stack.__table__.constraints if c.name == f"ck_{slug}_org"]
        assert str(check.sqltext) == f"org <> '{slug}'"


def test_literal_docstring_is_kept_as_written():
    class Literal(Factory):
        for source in data.sources:

            class Notes(Stack(BaseModel)):
                """Reads {source.missing} and {data}."""

                __name__ = f"Notes_{source.slug}"

                @GET("x")
                def x(self) -> dict:
                    return {}

    assert _expand(Literal, "docs")[0].__doc__ == "Reads {source.missing} and {data}."


class AttributeChunk(VectorModel):
    __tablename__ = "attribute_chunks"
    __vector__ = {"metric": "cosine"}

    chunk_id: str
    embedding: Vector[4]


def test_vector_options_of_the_template_win_over_the_base():
    class Vectors(Factory):
        for source in data.sources:

            class Chunks(Artefact(AttributeChunk)):
                __name__ = f"Chunks_{source.slug}"
                __tablename__ = f"{source.slug}_attribute_chunks"
                __vector__ = {"metric": "l2"}

    [chunks] = _expand(Vectors, "docs")

    assert chunks.__vector__ == {"metric": "l2"}


def test_helpers_descriptors_and_operations_bind_the_captured_values():
    class Methods(Factory):
        for source in data.sources:

            class Tools(Stack(BaseModel)):
                __name__ = f"Tools_{source.slug}"

                def helper(self) -> str:
                    return source.slug

                def _hidden(self) -> str:
                    return f"hidden {source.slug}"

                @staticmethod
                def static() -> str:
                    return source.slug

                @classmethod
                def label(cls) -> str:
                    return f"{cls.__name__}:{source.slug}"

                @property
                def slug(self) -> str:
                    return source.slug

                @cached_property
                def cached(self) -> str:
                    return source.slug

                @job
                async def index(self, item: str) -> str:
                    return source.slug

                @watch(f"{source.slug}/feed.json")
                def changed(self) -> None: ...

                @GET("x")
                def x(self) -> dict:
                    return {}

    docs, code = _expand(Methods)

    assert (docs.static(), code.static()) == ("docs", "code")
    assert docs.label() == "Tools_docs:docs"
    assert (docs.slug.fget(None), code.slug.fget(None)) == ("docs", "code")
    assert docs.__dict__["cached"].func(None) == "docs"
    assert docs._hidden(None) == "hidden docs"
    assert set(docs.get_job_methods()) == {"index"}
    private = docs.get_private_methods()
    assert set(private) == {"helper", "changed"}
    assert private["helper"]["original_method"](None) == "docs"
    assert private["changed"]["metadata"]["watchers"] == {"default": "docs/feed.json"}


def test_jobs_repeat_for_a_loop_inside_the_class():
    class Loops(Factory):
        for source in data.sources:

            class Runs(Stack(BaseModel)):
                __name__ = f"Runs_{source.slug}"

                for kind in source.kinds:

                    @job
                    async def index_kind(self) -> str:
                        return f"{source.slug}:{kind.slug}"

                    @POST(f"{kind.slug}")
                    def start_kind(self) -> dict:
                        return {}

    [runs] = _expand(Loops, "docs")

    assert set(runs.get_job_methods()) == {"index_a", "index_b"}
    assert "kind" not in vars(runs)


def test_zero_argument_super_reads_the_generated_class():
    class Base(BaseModel):
        @classmethod
        def title(cls) -> str:
            return "base"

    class Supers(Factory):
        for source in data.sources:

            class Child(Stack(Base)):
                __name__ = f"Child_{source.slug}"

                @classmethod
                def where_am_i(cls) -> str:
                    return __class__.__name__

                @GET("x")
                def x(self) -> dict:
                    return {}

    docs, code = _expand(Supers)

    assert (docs.where_am_i(), code.where_am_i()) == ("Child_docs", "Child_code")


def test_undecorated_method_cannot_use_an_inner_loop_variable():
    class Unbound(Factory):
        for source in data.sources:

            class Broken(Stack(BaseModel)):
                for kind in source.kinds:

                    def helper(self) -> str:
                        return kind.slug

    with pytest.raises(FactoryExpansionError, match="'Broken' cannot copy 'helper'.*'kind'"):
        _expand(Unbound, "docs")


def test_attribute_that_cannot_be_rendered_is_named():
    class Unrendered(Factory):
        for source in data.sources:

            class Broken(Stack(BaseModel)):
                LABEL = source.missing

                @GET("x")
                def x(self) -> dict:
                    return {}

    with pytest.raises(FactoryExpansionError, match="'Broken' cannot render 'LABEL'"):
        _expand(Unrendered, "docs")


def test_attribute_that_a_generated_class_cannot_keep_is_named():
    class Slots(Factory):
        class Broken(Stack(BaseModel)):
            __slots__ = ("cache",)

            @GET("x")
            def x(self) -> dict:
                return {}

    with pytest.raises(FactoryExpansionError, match="'Broken' declares '__slots__'"):
        _expand(Slots)
