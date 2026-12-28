"""Graph queries that editor hints and hovers share.

Facts come from loaded application metadata when it is trusted, and from source
analysis otherwise. A query returns `None` for a fact it cannot establish.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from .metadata_types import MetadataModel, MetadataRoute
from .reconciled_types import ReconciledDocument, ReconciledModel
from .source_types import SourceMethod, SourceModel

HTTP_DECORATORS = frozenset({"GET", "POST", "PUT", "PATCH", "DELETE"})
BODY_METHODS = frozenset({"POST", "PUT", "PATCH"})
MODEL_BASES = frozenset({"BaseModel", "Model", "StackemicModel"})
_CLASS_REPR = re.compile(r"<class '([\w.]+)'>")
_QUALIFIED = re.compile(r"\b(?:[A-Za-z_]\w*\.)+([A-Za-z_]\w*)")


def plural(count: int, noun: str) -> str:
    return f"{count} {noun}" if count == 1 else f"{count} {noun}s"


def short_type(value: str | None) -> str | None:
    """`<class 'shop.models.Item'>` and `list[shop.models.Item]` read as `Item`, `list[Item]`."""
    if not value:
        return None
    return _QUALIFIED.sub(r"\1", _CLASS_REPR.sub(r"\1", value))


def http_method(method: SourceMethod) -> str | None:
    for decorator in method.decorators:
        if decorator.name.upper() in HTTP_DECORATORS:
            return decorator.name.upper()
    return None


def route_base_path(path: str, route_base: str | None) -> str | None:
    """`/api/items/create` with route base `items` reads as `/api/items`."""
    if not route_base:
        return None
    segments = path.split("/")
    if route_base not in segments:
        return None
    return "/".join(segments[: segments.index(route_base) + 1])


@dataclass(frozen=True)
class StackFacts:
    table: str | None
    base: str | None
    over: str | None
    endpoints: int
    generated: tuple[str, ...]
    used_by: tuple[str, ...]


class AppGraph:
    def __init__(self, document: ReconciledDocument) -> None:
        self.document = document
        self.metadata = document.metadata

    # Models and Stacks ---------------------------------------------------------------

    def _metadata_key(self, model: MetadataModel) -> str:
        return f"{model.module}:{model.name}"

    def _metadata_model_named(self, name: str) -> MetadataModel | None:
        if self.metadata is None:
            return None
        matches = [model for model in self.metadata.models.values() if model.name == name]
        return matches[0] if len(matches) == 1 else None

    def _source_model_named(self, name: str) -> SourceModel | None:
        return next((model for model in self.document.source.models if model.name == name), None)

    def _source_table(self, model: SourceModel | None) -> str | None:
        if model is None:
            return None
        magic = next((item for item in model.magic if item.name == "__tablename__"), None)
        return magic.value if magic is not None and isinstance(magic.value, str) else None

    def stack_argument(self, model: SourceModel) -> str | None:
        """The model in `class Tags(Stack(Tag))`, or `None` for `Stack(BaseModel)`."""
        if model.name_range is None:
            return None
        for call in self.document.source.stack_calls:
            if call.range.start_line != model.name_range.start_line or not call.raw_arguments:
                continue
            argument = call.raw_arguments[0].text
            return None if argument in MODEL_BASES else argument
        return None

    def table_for_class(self, name: str) -> str | None:
        metadata_model = self._metadata_model_named(name)
        if metadata_model is not None and metadata_model.tablename:
            return metadata_model.tablename
        source_model = self._source_model_named(name)
        if source_model is None:
            return None
        over = self.stack_argument(source_model)
        return self.table_for_class(over) if over else self._source_table(source_model)

    def routes_of(self, model: ReconciledModel) -> tuple[MetadataRoute, ...]:
        if self.metadata is None or model.metadata is None:
            return ()
        key = self._metadata_key(model.metadata)
        return tuple(route for route in self.metadata.routes if route.owner_id == key)

    def route_base(self, model: ReconciledModel) -> str | None:
        route_base = model.metadata.route_base if model.metadata else None
        for route in self.routes_of(model):
            base = route_base_path(route.path, route_base)
            if base:
                return base
        return None

    def stack_facts(self, model: ReconciledModel) -> StackFacts:
        source = model.source
        assert source is not None
        over = self.stack_argument(source)
        authored = {field.name for field in source.fields}
        generated = (
            tuple(field.name for field in model.metadata.fields if field.name not in authored)
            if model.metadata is not None and not over
            else ()
        )
        return StackFacts(
            table=self.table_for_class(source.name),
            base=self.route_base(model),
            over=over,
            endpoints=sum(1 for method in source.methods if http_method(method)),
            generated=generated,
            used_by=self.used_by(source.name),
        )

    def used_by(self, name: str) -> tuple[str, ...]:
        """Stacks over the model `name`, such as `Tags` for `Tag`."""
        users = [
            model.name
            for model in self.document.source.models
            if model.name != name and self.stack_argument(model) == name
        ]
        if self.metadata is not None:
            metadata_model = self._metadata_model_named(name)
            key = self._metadata_key(metadata_model) if metadata_model else None
            users.extend(
                stack.name
                for stack in self.metadata.stacks.values()
                if key is not None and stack.primary == key and stack.name != name
            )
        return tuple(sorted(set(users)))

    # Routes ------------------------------------------------------------------------

    def route_for_call(self, owner: str, method_name: str) -> MetadataRoute | None:
        """The route behind `Owner.method(...)` for a Stack `Owner` of the app."""
        if self.metadata is None:
            return None
        owner_ids = {f"{module}:{owner}" for module in self._modules_for_name(owner)}
        for route in self.metadata.routes:
            if route.method_name == method_name and route.owner_id in owner_ids:
                return route
        return None

    def _modules_for_name(self, name: str) -> set[str]:
        modules = {
            model.module
            for model in self.document.models
            if model.metadata_name == name and model.module
        }
        source_module = next((model.module for model in self.document.models if model.module), None)
        for item in self.document.source.imports:
            if item.local_name != name or item.name != name:
                continue
            if item.level == 0:
                modules.add(item.module)
            elif source_module:
                package = source_module.split(".")[: -item.level]
                modules.add(".".join([*package, item.module] if item.module else package))
        if self.metadata is not None:
            modules.update(
                model.module
                for model in self.metadata.models.values()
                if model.name == name and model.module and not modules
            )
        return modules

    def stack_base(self, stack_name: str) -> str | None:
        if self.metadata is None:
            return None
        stack = next(
            (item for item in self.metadata.stacks.values() if item.name == stack_name), None
        )
        primary = self.metadata.models.get(stack.primary) if stack is not None else None
        for route in self.metadata.routes:
            if route.stack_name == stack_name and primary is not None:
                base = route_base_path(route.path, primary.route_base)
                if base:
                    return base
        return None


__all__ = [
    "AppGraph",
    "BODY_METHODS",
    "HTTP_DECORATORS",
    "StackFacts",
    "http_method",
    "plural",
    "route_base_path",
    "short_type",
]
