# Factory source bindings such as data and op are injected by the Factory metaclass.
# ruff: noqa: F821

import copy
import inspect
from dataclasses import dataclass
from enum import Enum
from types import SimpleNamespace
from typing import NamedTuple, Optional, get_type_hints
from urllib.parse import urlparse

import pytest
from pydantic import BaseModel as RequestModel
from stackemic import POST, Artefact, BaseModel, Factory, Stackemic
from stackemic.core.factories import expand_factory
from stackemic.core.factories.context import TemplateSymbol
from stackemic.core.models.decorators import endpoint_original
from stackemic.databases import SQLite


class OpenTabRequest(RequestModel):
    workspace_id: str
    surface: str


class CloseTabRequest(RequestModel):
    workspace_id: str
    label: str


class OpenTabResult(RequestModel):
    opened: bool


class CloseTabResult(RequestModel):
    closed: bool


class Mode(str, Enum):
    FAST = "fast"


class Point(NamedTuple):
    x: int
    y: int


@dataclass
class PathTarget:
    path: str = "/tmp"


SENTINEL: dict[str, str] = {}
ENDPOINT = urlparse("https://example.test/items")


def _catalog() -> SimpleNamespace:
    return SimpleNamespace(
        ops=[
            SimpleNamespace(
                name="tabs_open",
                model=OpenTabRequest,
                result=OpenTabResult,
                surface="code",
                label="open",
            ),
            SimpleNamespace(
                name="tabs_close",
                model=CloseTabRequest,
                result=CloseTabResult,
                surface="browser",
                label="close",
            ),
        ]
    )


class TypedOps(Factory):
    tag = "typed_ops"

    def load(self):
        return _catalog()

    for op in data.ops:

        class Op(Artefact(BaseModel)):
            __name__ = op.name
            opname: str = op.name

            @POST
            def call(self, body: op.model) -> op.result:
                return {"op": op.name, "body": body.model_dump()}


class DefaultedOps(Factory):
    tag = "defaulted_ops"

    def load(self):
        return _catalog()

    for op in data.ops:

        class Op(Artefact(BaseModel)):
            __name__ = f"{op.name}_defaults"
            opname: str = op.name

            @POST
            def call(self, surface: str = op.surface, *, label: str = op.label):
                return {"surface": surface, "label": label}


class PlainValueOps(Factory):
    tag = "plain_value_ops"

    def load(self):
        return _catalog()

    for op in data.ops:

        class Op(Artefact(BaseModel)):
            __name__ = f"{op.name}_plain"
            opname: str = op.name

            @POST
            def call(
                self,
                target: PathTarget,
                mode: Mode = Mode.FAST,
                point: Point = Point(1, 2),
                endpoint: object = ENDPOINT,
                template: str = "id={op}",
                tags: tuple = (op.surface, "fixed"),
                *,
                options: dict = SENTINEL,
            ) -> PathTarget:
                return {}


class StringAnnotatedOps(Factory):
    tag = "string_ops"

    def load(self):
        return _catalog()

    for op in data.ops:

        class Op(Artefact(BaseModel)):
            __name__ = f"{op.name}_strings"
            opname: str = op.name

            @POST
            def call(self, body: "op.model", previous: "Optional[op.model]" = None):
                return body.model_dump()


class MissingFieldOps(Factory):
    tag = "missing_ops"

    def load(self):
        return _catalog()

    for op in data.ops:

        class Op(Artefact(BaseModel)):
            __name__ = f"{op.name}_missing"
            opname: str = op.name

            @POST
            def call(self, body: op.request_schema):
                return body


def _generated_calls(factory_cls) -> dict[str, object]:
    return {
        stack.__name__: endpoint_original(vars(stack)["call"])
        for stack in expand_factory(factory_cls).stacks
    }


def test_template_symbol_attribute_access_extends_the_template_path():
    symbol = TemplateSymbol(("op",))

    assert symbol.model.path == ("op", "model")


@pytest.mark.parametrize(
    "name", ["__deepcopy__", "__copy__", "__get_pydantic_core_schema__", "__wrapped__"]
)
def test_template_symbol_rejects_dunder_attribute_lookup(name):
    symbol = TemplateSymbol(("op",))

    with pytest.raises(AttributeError, match=name):
        getattr(symbol, name)
    assert not hasattr(symbol, name)


def test_template_symbol_survives_copy_protocols():
    symbol = TemplateSymbol(("op", "model"))

    assert copy.copy(symbol).path == ("op", "model")
    assert copy.deepcopy(symbol).path == ("op", "model")


def test_factory_renders_method_annotations_from_loop_values():
    calls = _generated_calls(TypedOps)

    open_hints = calls["tabs_open"].__annotations__
    close_hints = calls["tabs_close"].__annotations__
    assert open_hints == {"body": OpenTabRequest, "return": OpenTabResult}
    assert close_hints == {"body": CloseTabRequest, "return": CloseTabResult}


def test_factory_renders_method_defaults_from_loop_values():
    calls = _generated_calls(DefaultedOps)

    open_parameters = inspect.signature(calls["tabs_open_defaults"]).parameters
    close_parameters = inspect.signature(calls["tabs_close_defaults"]).parameters
    assert open_parameters["surface"].default == "code"
    assert open_parameters["label"].default == "open"
    assert close_parameters["surface"].default == "browser"
    assert close_parameters["label"].default == "close"


def test_factory_keeps_plain_annotations_and_defaults_unchanged():
    calls = _generated_calls(PlainValueOps)

    for name, surface in (("tabs_open_plain", "code"), ("tabs_close_plain", "browser")):
        call = calls[name]
        parameters = inspect.signature(call).parameters
        assert call.__annotations__["target"] is PathTarget
        assert call.__annotations__["return"] is PathTarget
        assert parameters["mode"].default is Mode.FAST
        assert type(parameters["point"].default) is Point
        assert parameters["endpoint"].default is ENDPOINT
        assert parameters["template"].default == "id={op}"
        assert parameters["options"].default is SENTINEL
        assert parameters["tags"].default == (surface, "fixed")


def test_factory_resolves_string_annotations_against_loop_values():
    calls = _generated_calls(StringAnnotatedOps)

    open_hints = get_type_hints(calls["tabs_open_strings"])
    close_hints = get_type_hints(calls["tabs_close_strings"])
    assert open_hints["body"] is OpenTabRequest
    assert open_hints["previous"] == Optional[OpenTabRequest]
    assert close_hints["body"] is CloseTabRequest
    assert close_hints["previous"] == Optional[CloseTabRequest]


def test_factory_annotation_with_missing_source_field_fails_expansion():
    with pytest.raises(AttributeError, match="request_schema"):
        expand_factory(MissingFieldOps)


def test_stackemic_boots_with_typed_artefact_request_models():
    api = Stackemic(
        "typed-ops",
        factories=[TypedOps],
        database=SQLite(),
        mode="dev",
        schema_management={"mode": "bootstrap"},
    )

    stack_names = {stack.__name__ for stack in api._stacks}
    assert {"tabs_open", "tabs_close"} <= stack_names
