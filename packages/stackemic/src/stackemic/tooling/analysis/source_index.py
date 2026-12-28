from __future__ import annotations

import ast
import io
import re
import tokenize
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from .mcp_server_source import mcp_server_call
from .source_types import (
    SourceAppCall,
    SourceBodyReference,
    SourceColumn,
    SourceDecorator,
    SourceDecoratorOption,
    SourceDictionaryKey,
    SourceEndpointDictionary,
    SourceExpression,
    SourceField,
    SourceImport,
    SourceIndex,
    SourceMagic,
    SourceMcpServer,
    SourceMethod,
    SourceModel,
    SourcePlugin,
    SourcePluginOption,
    SourceRange,
    SourceStackCall,
    SourceWatchTarget,
)

HTTP_VERBS = {"GET", "POST", "PATCH", "PUT", "DELETE", "OPTIONS", "TRACE"}
MODEL_BASE_NAMES = {"BaseModel", "Model", "StackemicModel"}
CONSTELLATION_BASES = {"Constellation"}
FACTORY_BASES = {"Factory"}
PLUGIN_BASE_NAMES = {"ConfiguredPlugin"}
VERB_NAMES = {"get", "post", "put", "patch", "delete"}


def index_source(path: Path, source: str) -> SourceIndex:
    tree = ast.parse(source, filename=str(path))
    index = _Extractor(path, source)
    index.annotation_aliases.extend(_module_annotation_aliases(tree))
    index.visit(tree)
    return index.to_facts()


def _module_annotation_aliases(tree: ast.Module) -> tuple[tuple[str, str], ...]:
    """Collect module-local aliases without evaluating application code."""
    aliases: list[tuple[str, str]] = []
    type_alias_node = getattr(ast, "TypeAlias", None)
    for statement in tree.body:
        target: ast.AST | None = None
        value: ast.AST | None = None
        if (
            isinstance(statement, ast.Assign)
            and len(statement.targets) == 1
            and isinstance(statement.targets[0], ast.Name)
        ):
            target = statement.targets[0]
            value = statement.value
        elif isinstance(statement, ast.AnnAssign) and isinstance(statement.target, ast.Name):
            annotation_name = _expr_text(statement.annotation) or ""
            if annotation_name.rsplit(".", 1)[-1] != "TypeAlias":
                continue
            target = statement.target
            value = statement.value
        elif type_alias_node is not None and isinstance(statement, type_alias_node):
            target = statement.name
            value = statement.value
        if not isinstance(target, ast.Name) or not _is_annotation_alias_value(value):
            continue
        rendered = _expr_text(value)
        if rendered:
            aliases.append((target.id, rendered))
    return tuple(aliases)


def _is_annotation_alias_value(node: ast.AST | None) -> bool:
    if isinstance(node, (ast.Name, ast.Attribute, ast.Subscript)):
        return True
    if isinstance(node, ast.Constant):
        return isinstance(node.value, str)
    return (
        isinstance(node, ast.BinOp)
        and isinstance(node.op, ast.BitOr)
        and _is_annotation_alias_value(node.left)
        and _is_annotation_alias_value(node.right)
    )


def _literal_node_text(node: ast.AST | None) -> object | None:
    if node is None:
        return None
    if isinstance(node, ast.Constant):
        return node.value
    if isinstance(node, ast.List):
        return [_literal_node_text(item) for item in node.elts]
    if isinstance(node, ast.Tuple):
        return tuple(_literal_node_text(item) for item in node.elts)
    if isinstance(node, ast.Set):
        return {_literal_node_text(item) for item in node.elts}
    if isinstance(node, ast.Dict):
        return {
            _literal_node_text(k): _literal_node_text(v)
            for k, v in zip(node.keys, node.values, strict=False)
            if _literal_node_text(k) is not None
        }
    if isinstance(node, ast.Name):
        return node.id
    return None


def _expression_fact(
    path: Path, node: ast.AST, fallback_line: int, fallback_col: int
) -> SourceExpression:
    value = _literal_node_text(node)
    text = _expr_text(node) or ""
    if isinstance(node, ast.Name):
        return SourceExpression(
            kind="name",
            text=node.id,
            value=value,
            range=_node_range(path, node, fallback_line, fallback_col),
        )
    if isinstance(node, ast.Constant):
        if isinstance(node.value, str):
            return SourceExpression(
                kind="string",
                text=text,
                value=node.value,
                range=_node_range(path, node, fallback_line, fallback_col),
            )
        if isinstance(node.value, (int, float)):
            return SourceExpression(
                kind="number",
                text=text,
                value=node.value,
                range=_node_range(path, node, fallback_line, fallback_col),
            )
    if isinstance(node, ast.Dict):
        return SourceExpression(
            kind="dict",
            text=text,
            value=value,
            range=_node_range(path, node, fallback_line, fallback_col),
        )
    if isinstance(node, ast.List):
        return SourceExpression(
            kind="list",
            text=text,
            value=value,
            range=_node_range(path, node, fallback_line, fallback_col),
        )
    if isinstance(node, ast.Tuple):
        return SourceExpression(
            kind="tuple",
            text=text,
            value=value,
            range=_node_range(path, node, fallback_line, fallback_col),
        )
    if isinstance(node, ast.Set):
        return SourceExpression(
            kind="set",
            text=text,
            value=value,
            range=_node_range(path, node, fallback_line, fallback_col),
        )
    if isinstance(node, ast.Call):
        return SourceExpression(
            kind="call",
            text=text,
            value=None,
            range=_node_range(path, node, fallback_line, fallback_col),
        )
    return SourceExpression(
        kind="unknown",
        text=text,
        value=value,
        range=_node_range(path, node, fallback_line, fallback_col),
    )


def _expr_name(node: ast.AST | None) -> str | None:
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        return node.attr
    return None


def _class_name(node: ast.AST) -> str | None:
    """The name of a class that an expression names, by the naming convention of classes."""
    name = _expr_name(node)
    return name if name and name.lstrip("_")[:1].isupper() else None


def _literal_str(node: ast.AST | None) -> str | None:
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    return None


def _literal_bool(node: ast.AST | None) -> bool | None:
    if isinstance(node, ast.Constant) and isinstance(node.value, bool):
        return node.value
    return None


def _literal_globs(node: ast.AST) -> tuple[str, ...] | None:
    single = _literal_str(node)
    if single is not None:
        return (single,)
    if isinstance(node, (ast.Tuple, ast.List)):
        values = [_literal_str(item) for item in node.elts]
        if all(value is not None for value in values):
            return tuple(value for value in values if value is not None)
    return None


def _glob_ranges(path: Path, node: ast.AST | None, line: int, col: int) -> tuple[SourceRange, ...]:
    """The range of each value that ``_literal_globs`` returns, in the same order."""
    if node is None:
        return ()
    items = node.elts if isinstance(node, (ast.Tuple, ast.List)) else [node]
    return tuple(_node_range(path, item, line, col) for item in items)


def _watch_targets(
    path: Path, source: str, decorator: ast.AST, line: int, col: int
) -> tuple[SourceWatchTarget, ...]:
    """The watched paths of one ``@watch(...)`` call: files and ``Folder(...)`` calls."""

    if not isinstance(decorator, ast.Call):
        return ()
    entries: list[tuple[str, ast.AST]] = [("default", arg) for arg in decorator.args[:1]]
    entries += [(kw.arg, kw.value) for kw in decorator.keywords if kw.arg]
    targets: list[SourceWatchTarget] = []
    for name, value in entries:
        text = ast.get_source_segment(source, value) or _expr_text(value) or ""
        value_range = _node_range(path, value, line, col)
        if not (isinstance(value, ast.Call) and _expr_name(value.func) == "Folder"):
            targets.append(
                SourceWatchTarget(
                    name=name, kind="file", text=text, range=value_range, path=_literal_str(value)
                )
            )
            continue
        options = {kw.arg: kw.value for kw in value.keywords if kw.arg}
        path_node = value.args[0] if value.args else options.get("path")
        location_node = options.get("location")
        include_node = options.get("include")
        exclude_node = options.get("exclude")
        recursive_node = options.get("recursive")
        targets.append(
            SourceWatchTarget(
                name=name,
                kind="folder",
                text=text,
                range=value_range,
                path="" if path_node is None else _literal_str(path_node),
                location="project" if location_node is None else _literal_str(location_node),
                include=() if include_node is None else _literal_globs(include_node),
                exclude=() if exclude_node is None else _literal_globs(exclude_node),
                recursive=True if recursive_node is None else _literal_bool(recursive_node),
                path_range=None if path_node is None else _node_range(path, path_node, line, col),
                include_ranges=_glob_ranges(path, include_node, line, col),
                exclude_ranges=_glob_ranges(path, exclude_node, line, col),
            )
        )
    return tuple(targets)


def _is_relationship_declaration(node: ast.AST | None) -> bool:
    return isinstance(node, ast.Call) and _expr_name(node.func) == "relationship"


def _expr_text(node: ast.AST | None) -> str | None:
    if node is None:
        return None
    try:
        return ast.unparse(node)
    except Exception:
        return None


_ENDPOINT_ACCESSORS: dict[tuple[str, str], Literal["cli", "mcp"]] = {
    ("typer", "application"): "cli",
    ("fastmcp", "server"): "mcp",
}
_ENDPOINT_LAYERS = frozenset({"endpoints", "common", "extend"})


def _option_dictionaries(value: ast.AST) -> list[ast.Dict]:
    """Options dictionary literals of one selector mapping or selector list."""

    if isinstance(value, (ast.List, ast.Tuple)):
        found: list[ast.Dict] = []
        for entry in value.elts:
            if isinstance(entry, ast.Dict):
                found.extend(_option_dictionaries(entry))
        return found
    if isinstance(value, ast.Dict):
        return [item for item in value.values if isinstance(item, ast.Dict)]
    return []


def _keyword_value_map(keywords: list[ast.keyword]) -> dict[str, ast.AST | None]:
    return {kw.arg: kw.value for kw in keywords if kw.arg}


def _node_range(
    path: Path, node: ast.AST | None, fallback_line: int, fallback_col: int
) -> SourceRange:
    if node is None:
        return SourceRange(
            path=path,
            start_line=fallback_line,
            start_col=fallback_col,
            end_line=fallback_line,
            end_col=fallback_col,
        )
    return SourceRange(
        path=path,
        start_line=getattr(node, "lineno", fallback_line),
        start_col=getattr(node, "col_offset", fallback_col),
        end_line=getattr(node, "end_lineno", getattr(node, "lineno", fallback_line)),
        end_col=getattr(node, "end_col_offset", getattr(node, "col_offset", fallback_col)),
    )


_LINE_BREAK = re.compile(r"\r\n|\r|\n")
_COLUMN_CALLS = {"mapped_column", "Column"}
_APPLICATION_CALL = "Stackemic"


def _call_name(node: ast.AST | None) -> str | None:
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        return node.attr
    return None


def _column_facts(value: ast.AST | None) -> SourceColumn | None:
    """Read column facts from `mapped_column(...)` or `Column(...)`."""
    if not isinstance(value, ast.Call) or _call_name(value.func) not in _COLUMN_CALLS:
        return None
    column_type: str | None = None
    foreign_table: str | None = None
    for argument in value.args:
        if isinstance(argument, ast.Call) and _call_name(argument.func) == "ForeignKey":
            target = argument.args[0] if argument.args else None
            if isinstance(target, ast.Constant) and isinstance(target.value, str):
                foreign_table = target.value.partition(".")[0] or None
        elif column_type is None and isinstance(argument, (ast.Name, ast.Attribute, ast.Call)):
            column_type = _expr_text(argument)
    flags = {
        keyword.arg: keyword.value.value
        for keyword in value.keywords
        if keyword.arg and isinstance(keyword.value, ast.Constant)
    }
    nullable = flags.get("nullable")
    return SourceColumn(
        column_type=column_type,
        primary_key=flags.get("primary_key") is True,
        unique=flags.get("unique") is True,
        nullable=nullable if isinstance(nullable, bool) else None,
        foreign_table=foreign_table,
    )


def _header_end_line(lines: list[str], node: ast.FunctionDef | ast.AsyncFunctionDef) -> int | None:
    """Return the line of the `:` that ends a function signature."""
    text = "\n".join(lines[node.lineno - 1 :])
    depth = 0
    try:
        for token in tokenize.generate_tokens(io.StringIO(text).readline):
            if token.type != tokenize.OP:
                continue
            if token.string in "([{":
                depth += 1
            elif token.string in ")]}":
                depth -= 1
            elif token.string == ":" and depth == 0:
                return node.lineno + token.start[0] - 1
    except (tokenize.TokenError, SyntaxError):
        return None
    return None


def _definition_name_range(
    path: Path, lines: list[str], node: ast.ClassDef | ast.FunctionDef | ast.AsyncFunctionDef
) -> SourceRange | None:
    """Return the range of the name in ``class Name`` or ``[async] def name``.

    Columns are UTF-8 byte offsets, like ``ast`` column offsets.
    """
    if not 0 < node.lineno <= len(lines):
        return None
    line = lines[node.lineno - 1]
    start = len(line.encode("utf-8")[: node.col_offset].decode("utf-8", errors="ignore"))
    keyword = "class" if isinstance(node, ast.ClassDef) else r"(?:async\s+)?def"
    match = re.compile(rf"{keyword}\s+({re.escape(node.name)})\b").match(line, start)
    if match is None:
        return None
    name_start = len(line[: match.start(1)].encode("utf-8"))
    return SourceRange(
        path=path,
        start_line=node.lineno,
        start_col=name_start,
        end_line=node.lineno,
        end_col=name_start + len(node.name.encode("utf-8")),
    )


def _keyword_name_range(
    path: Path, keyword: ast.keyword, fallback_line: int, fallback_col: int
) -> SourceRange:
    start_line = getattr(keyword, "lineno", fallback_line)
    start_col = getattr(keyword, "col_offset", fallback_col)
    end_col = start_col + len(keyword.arg or "")
    return SourceRange(
        path=path,
        start_line=start_line,
        start_col=start_col,
        end_line=start_line,
        end_col=end_col,
    )


def _is_legacy_placeholder(name: str) -> bool:
    return bool(re.match(r"^_", name))


def _is_known_name(name: str, known: set[str]) -> bool:
    if name in known:
        return True
    return False


@dataclass(frozen=True)
class _ClassClassification:
    base_names: tuple[str, ...]
    composed_models: tuple[str, ...]
    is_constellation: bool
    is_factory: bool
    is_factory_template: bool
    is_model: bool
    is_plugin: bool
    is_stack_surface: bool
    likely_plugin: bool


@dataclass(frozen=True)
class _ClassMembers:
    fields: tuple[SourceField, ...]
    methods: tuple[SourceMethod, ...]
    magic: tuple[SourceMagic, ...]


class _Extractor(ast.NodeVisitor):
    def __init__(self, path: Path, source: str) -> None:
        self.path = path
        self.source = source
        self._lines = _LINE_BREAK.split(source)
        self._class_names = set[str]()
        self.imports: dict[str, str] = {}
        self.module_aliases: dict[str, str] = {}
        self.model_facts: list[tuple[SourceModel, dict[str, int]]] = []
        self.stack_calls: list[SourceStackCall] = []
        self.app_calls: list[SourceAppCall] = []
        self.plugins: list[SourcePlugin] = []
        self.source_imports: list[SourceImport] = []
        self.plugin_calls: list[tuple[str, tuple[str, ...], SourceRange]] = []
        self.plugin_classes: list[tuple[str, SourceRange]] = []
        self.plugin_options: list[SourcePluginOption] = []
        self.annotation_aliases: list[tuple[str, str]] = []
        self.endpoint_dictionaries: list[SourceEndpointDictionary] = []
        self.mcp_servers: list[SourceMcpServer] = []
        self.pending_class: SourceModel | None = None
        self._factory_depth = 0

    # --- import tracking
    def _register_import(self, module: str, alias: str | None, names: list[str]) -> None:
        if module == "stackemic":
            for name in names:
                self.imports[alias or name] = name

    def visit_Import(self, node: ast.Import) -> None:
        for alias in node.names:
            self.source_imports.append(
                SourceImport(
                    module=alias.name,
                    name="",
                    local_name=alias.asname or alias.name,
                    level=0,
                    range=_node_range(self.path, alias, node.lineno, node.col_offset),
                )
            )
            if alias.name == "stackemic":
                self.module_aliases[alias.asname or alias.name] = alias.name
        self.generic_visit(node)

    def visit_ImportFrom(self, node: ast.ImportFrom) -> None:
        module = node.module or ""
        for alias in node.names:
            if alias.name == "*":
                continue
            self.source_imports.append(
                SourceImport(
                    module=module,
                    name=alias.name,
                    local_name=alias.asname or alias.name,
                    level=node.level,
                    range=_node_range(self.path, alias, node.lineno, node.col_offset),
                )
            )
            if module.endswith("stackemic"):
                self.imports[alias.asname or alias.name] = alias.name
        self.generic_visit(node)

    def visit_ClassDef(self, node: ast.ClassDef) -> None:
        self._class_names.add(node.name)
        classification = self._classify_class(node)
        members = self._extract_class_members(node)
        self._record_model_class(node, classification, members)
        self._record_plugin_class(node, classification)
        self._visit_class_body(node, is_factory=classification.is_factory)

    def _classify_class(self, node: ast.ClassDef) -> _ClassClassification:
        is_model = False
        is_constellation = False
        is_factory = False
        is_plugin = False
        is_stack_surface = False
        base_names: list[str] = []
        composed_models: list[str] = []
        for base in node.bases:
            base_name = _expr_name(base)
            if base_name:
                base_names.append(base_name)
                if base_name in MODEL_BASE_NAMES:
                    is_model = True
                if base_name in CONSTELLATION_BASES:
                    is_constellation = True
                if base_name in FACTORY_BASES:
                    is_factory = True
                if base_name in PLUGIN_BASE_NAMES:
                    is_plugin = True
            if isinstance(base, ast.Call):
                call_name = _expr_name(base.func)
                if call_name and _is_known_name(call_name, self._known_stack_symbols):
                    is_stack_surface = True
                    base_names.append("Stack")
                    composed_models.extend(
                        model_name
                        for argument in base.args
                        if (model_name := _expr_name(argument)) is not None
                    )
                    if base.args and _expr_name(base.args[0]) in MODEL_BASE_NAMES:
                        is_model = True
                    self._record_stack_call(base, node.lineno, node.col_offset, base)
        return _ClassClassification(
            base_names=tuple(base_names),
            composed_models=tuple(composed_models),
            is_constellation=is_constellation,
            is_factory=is_factory,
            is_factory_template=self._factory_depth > 0,
            is_model=is_model,
            is_plugin=is_plugin,
            is_stack_surface=is_stack_surface,
            likely_plugin=node.name.endswith("Plugin"),
        )

    def _extract_class_members(self, node: ast.ClassDef) -> _ClassMembers:
        fields: list[SourceField] = []
        methods: list[SourceMethod] = []
        magic: dict[str, SourceMagic] = {}
        for member in node.body:
            if isinstance(member, ast.AnnAssign):
                self._record_annotated_member(node, member, fields, magic)
            elif isinstance(member, ast.Assign):
                self._record_assigned_member(node, member, fields, magic)
            elif isinstance(member, (ast.FunctionDef, ast.AsyncFunctionDef)):
                methods.append(self._parse_method(node.name, member))
        return _ClassMembers(tuple(fields), tuple(methods), tuple(magic.values()))

    def _record_annotated_member(
        self,
        node: ast.ClassDef,
        member: ast.AnnAssign,
        fields: list[SourceField],
        magic: dict[str, SourceMagic],
    ) -> None:
        target = member.target
        if not isinstance(target, ast.Name) or _is_relationship_declaration(member.value):
            return
        if target.id.startswith("__"):
            magic[target.id] = self._magic_fact(target.id, target, member.value, member)
            return
        if _is_legacy_placeholder(target.id):
            return
        annotation_range = (
            _node_range(self.path, member.annotation, member.lineno, member.col_offset)
            if member.annotation
            else None
        )
        fields.append(
            SourceField(
                name=target.id,
                annotation=_expr_text(member.annotation),
                line=getattr(member, "lineno", node.lineno),
                range=_node_range(self.path, target, member.lineno, member.col_offset),
                annotation_range=annotation_range,
                statement_end_line=member.end_lineno,
                column=_column_facts(member.value),
                has_value=member.value is not None,
            )
        )

    def _record_assigned_member(
        self,
        node: ast.ClassDef,
        member: ast.Assign,
        fields: list[SourceField],
        magic: dict[str, SourceMagic],
    ) -> None:
        if len(member.targets) != 1 or _is_relationship_declaration(member.value):
            return
        target = member.targets[0]
        if not isinstance(target, ast.Name):
            return
        if target.id.startswith("__"):
            magic[target.id] = self._magic_fact(target.id, target, member.value, member)
            return
        fields.append(
            SourceField(
                name=target.id,
                annotation=None,
                line=getattr(member, "lineno", node.lineno),
                range=_node_range(self.path, target, member.lineno, member.col_offset),
                annotation_range=None,
                statement_end_line=member.end_lineno,
                column=_column_facts(member.value),
            )
        )

    def _magic_fact(
        self,
        name: str,
        target: ast.AST,
        value: ast.AST | None,
        member: ast.AST,
    ) -> SourceMagic:
        fallback_line = getattr(member, "lineno", 1)
        fallback_column = getattr(member, "col_offset", 0)
        return SourceMagic(
            name=name,
            value=_literal_node_text(value),
            range=_node_range(self.path, target, fallback_line, fallback_column),
            value_range=_node_range(self.path, value, fallback_line, fallback_column),
        )

    def _record_model_class(
        self,
        node: ast.ClassDef,
        classification: _ClassClassification,
        members: _ClassMembers,
    ) -> None:
        if (
            classification.is_model
            or classification.is_constellation
            or classification.is_stack_surface
            or node.name in self._known_stackemic_model_like
        ):
            model = SourceModel(
                name=node.name,
                bases=classification.base_names,
                fields=members.fields,
                methods=members.methods,
                magic=members.magic,
                path=self.path,
                range=_node_range(self.path, node, node.lineno, node.col_offset),
                name_range=_definition_name_range(self.path, self._lines, node),
                is_constellation=classification.is_constellation,
                is_factory_template=classification.is_factory_template,
                is_stack_surface=classification.is_stack_surface,
                composed_models=classification.composed_models,
            )
            self.model_facts.append((model, {field.name: 1 for field in members.fields}))

    def _record_plugin_class(
        self,
        node: ast.ClassDef,
        classification: _ClassClassification,
    ) -> None:
        has_build = any(
            isinstance(member, (ast.FunctionDef, ast.AsyncFunctionDef)) and member.name == "build"
            for member in node.body
        )
        if not (classification.is_plugin or has_build or classification.likely_plugin):
            return
        plugin_name: str | None = None
        class_has_name = False
        required: list[str] = []
        defaults: list[str] = []
        options: list[str] = []
        for member in node.body:
            if isinstance(member, ast.Assign):
                discovered_name = self._plugin_name(node, member)
                if discovered_name is not None:
                    plugin_name = discovered_name
                    class_has_name = True
            elif isinstance(member, ast.AnnAssign):
                self._record_plugin_option(member, required, defaults, options)
        if class_has_name or classification.is_plugin or classification.likely_plugin:
            self.plugins.append(
                SourcePlugin(
                    name=node.name,
                    plugin_name=plugin_name or node.name,
                    required_options=tuple(dict.fromkeys(required)),
                    default_options=tuple(defaults),
                    optional_options=tuple(options),
                    path=self.path,
                )
            )

    @staticmethod
    def _plugin_name(node: ast.ClassDef, member: ast.Assign) -> str | None:
        if len(member.targets) != 1 or not isinstance(member.targets[0], ast.Name):
            return None
        if member.targets[0].id != "name":
            return None
        raw_name = _literal_node_text(member.value)
        return raw_name if isinstance(raw_name, str) else str(raw_name or node.name)

    @staticmethod
    def _record_plugin_option(
        member: ast.AnnAssign,
        required: list[str],
        defaults: list[str],
        options: list[str],
    ) -> None:
        if not isinstance(member.target, ast.Name) or member.target.id.startswith("__"):
            return
        option_name = member.target.id
        options.append(option_name)
        if isinstance(member.value, ast.Call) and _expr_name(member.value.func) == "option":
            option_kwargs = _keyword_value_map(member.value.keywords)
            if (
                option_kwargs.get("default") is not None
                or option_kwargs.get("default_factory") is not None
            ):
                defaults.append(option_name)
            else:
                required.append(option_name)
            return
        (required if member.value is None else defaults).append(option_name)

    def _visit_class_body(self, node: ast.ClassDef, *, is_factory: bool) -> None:
        if is_factory:
            self._factory_depth += 1
            try:
                self.generic_visit(node)
            finally:
                self._factory_depth -= 1
        else:
            self.generic_visit(node)

    @property
    def _known_stackemic_model_like(self) -> set[str]:
        return set(self.imports.values())

    @property
    def _known_http_decorators(self) -> set[str]:
        return HTTP_VERBS | {name for name in self.imports.values() if name in HTTP_VERBS}

    @property
    def _known_stack_symbols(self) -> set[str]:
        return {"Stack", "stack"} | {name for name in self.imports.values() if name == "Stack"}

    def _parse_method(
        self,
        model_name: str,
        node: ast.FunctionDef | ast.AsyncFunctionDef,
    ) -> SourceMethod:
        args: list[str] = []
        annotations: list[tuple[str, str | None]] = []
        parameter_defaults: list[tuple[str, str | None]] = []
        arg_ranges: list[SourceRange] = []
        annotation_ranges: list[SourceRange | None] = []
        return_annotation = _expr_text(node.returns)

        positional_args = [*node.args.posonlyargs, *node.args.args]
        default_offset = len(positional_args) - len(node.args.defaults)
        defaults_by_name = {
            positional_args[index + default_offset].arg: _expr_text(default)
            for index, default in enumerate(node.args.defaults)
        }

        for arg in positional_args:
            args.append(arg.arg)
            annotations.append((arg.arg, _expr_text(arg.annotation)))
            parameter_defaults.append((arg.arg, defaults_by_name.get(arg.arg)))
            arg_ranges.append(_node_range(self.path, arg, node.lineno, node.col_offset))
            annotation_ranges.append(
                _node_range(self.path, arg.annotation, node.lineno, node.col_offset)
                if arg.annotation
                else None
            )

        def _collect_body_references(
            method_node: ast.FunctionDef | ast.AsyncFunctionDef,
        ) -> list[SourceBodyReference]:
            refs: list[SourceBodyReference] = []

            class _Visitor(ast.NodeVisitor):
                def visit_Call(self_inner, call_node: ast.Call) -> None:  # noqa: N802
                    func = call_node.func
                    if isinstance(func, ast.Name):
                        refs.append(
                            SourceBodyReference(
                                kind="call",
                                name=func.id,
                                range=_node_range(
                                    self.path, func, method_node.lineno, method_node.col_offset
                                ),
                                owner_method=method_node.name,
                            )
                        )
                    elif isinstance(func, ast.Attribute):
                        reference_name = _expr_text(func) or func.attr
                        root, dot, member = reference_name.partition(".")
                        if self.imports.get(root) == "Stream":
                            reference_name = "Stream" + dot + member
                        elif self.module_aliases.get(root) == "stackemic" and member.startswith(
                            "Stream."
                        ):
                            reference_name = member
                        refs.append(
                            SourceBodyReference(
                                kind="attribute_call",
                                name=reference_name,
                                range=_node_range(
                                    self.path, func, method_node.lineno, method_node.col_offset
                                ),
                                owner_method=method_node.name,
                                arguments=tuple(_expr_text(arg) for arg in call_node.args),
                                call_range=_node_range(
                                    self.path,
                                    call_node,
                                    method_node.lineno,
                                    method_node.col_offset,
                                ),
                            )
                        )
                    self_inner.generic_visit(call_node)

                def visit_Attribute(self_inner, attr_node: ast.Attribute) -> None:  # noqa: N802
                    if (
                        attr_node.attr == "Stream"
                        and isinstance(attr_node.value, ast.Name)
                        and self.module_aliases.get(attr_node.value.id) == "stackemic"
                    ):
                        refs.append(
                            SourceBodyReference(
                                kind="name",
                                name="Stream",
                                range=_node_range(
                                    self.path, attr_node, method_node.lineno, method_node.col_offset
                                ),
                                owner_method=method_node.name,
                            )
                        )
                    self_inner.generic_visit(attr_node)

                def visit_Name(self_inner, name_node: ast.Name) -> None:  # noqa: N802
                    canonical_name = self.imports.get(name_node.id, name_node.id)
                    if canonical_name in {
                        "Stream",
                        "Session",
                        "sqlite_session_factory",
                        "sqlalchemy_session_factory",
                        "create_engine",
                    }:
                        refs.append(
                            SourceBodyReference(
                                kind="name",
                                name=canonical_name,
                                range=_node_range(
                                    self.path, name_node, method_node.lineno, method_node.col_offset
                                ),
                                owner_method=method_node.name,
                            )
                        )

            _Visitor().visit(method_node)
            return refs

        body_refs = _collect_body_references(node)

        decorator_facts: list[SourceDecorator] = []
        for decorator in node.decorator_list:
            decorator_name = _expr_name(decorator)
            if decorator_name in {"staticmethod", "classmethod"}:
                decorator_facts.append(
                    SourceDecorator(
                        name=decorator_name,
                        args=tuple(),
                        kwargs=tuple(),
                        route=None,
                    )
                )
                continue

            if isinstance(decorator, ast.Call):
                decorator_name = _expr_name(decorator.func)
                args_text: list[str | None] = [
                    _expr_text(arg) if _expr_text(arg) is not None else None
                    for arg in decorator.args
                ]
                kwargs_text: list[tuple[str, str | None]] = [
                    (kw.arg, _expr_text(kw.value)) for kw in decorator.keywords if kw.arg
                ]
            elif isinstance(deirect := decorator, ast.Name | ast.Attribute):
                decorator_name = _expr_name(deirect)
                args_text = []
                kwargs_text = []
            else:
                args_text = []
                kwargs_text = []

            if decorator_name is None:
                continue
            root, _, member = decorator_name.partition(".")
            if self.module_aliases.get(root) == "stackemic" and member:
                decorator_name = member
            decorator_name = self.imports.get(decorator_name, decorator_name)
            if _is_known_name(decorator_name, self._known_http_decorators | {"STREAM"}):
                route_node = (
                    decorator.args[0]
                    if isinstance(decorator, ast.Call)
                    and decorator.args
                    and isinstance(decorator.args[0], ast.Constant)
                    and isinstance(decorator.args[0].value, str)
                    else None
                )
                route = args_text[0] if route_node is not None else None
                decorator_name_node = (
                    decorator.func if isinstance(decorator, ast.Call) else decorator
                )
                option_ranges = (
                    tuple(
                        SourceDecoratorOption(
                            name=kw.arg,
                            value=_expr_text(kw.value),
                            range=_node_range(self.path, kw, node.lineno, node.col_offset),
                            value_range=_node_range(
                                self.path, kw.value, node.lineno, node.col_offset
                            ),
                            source_text=ast.get_source_segment(self.source, kw.value),
                        )
                        for kw in decorator.keywords
                        if isinstance(kw, ast.keyword) and kw.arg is not None
                    )
                    if isinstance(decorator, ast.Call)
                    else tuple()
                )
                decorator_facts.append(
                    SourceDecorator(
                        name=decorator_name,
                        args=tuple(args_text),
                        kwargs=tuple(kwargs_text),
                        range=_node_range(self.path, decorator, node.lineno, node.col_offset),
                        name_range=_node_range(
                            self.path, decorator_name_node, node.lineno, node.col_offset
                        ),
                        option_ranges=option_ranges,
                        route=route,
                        route_range=(
                            _node_range(self.path, route_node, node.lineno, node.col_offset)
                            if route_node is not None
                            else None
                        ),
                    )
                )
            else:
                decorator_name_node = (
                    decorator.func if isinstance(decorator, ast.Call) else decorator
                )
                option_ranges = (
                    tuple(
                        SourceDecoratorOption(
                            name=kw.arg,
                            value=_expr_text(kw.value),
                            range=_node_range(self.path, kw, node.lineno, node.col_offset),
                            value_range=_node_range(
                                self.path, kw.value, node.lineno, node.col_offset
                            ),
                            source_text=ast.get_source_segment(self.source, kw.value),
                        )
                        for kw in decorator.keywords
                        if isinstance(kw, ast.keyword) and kw.arg is not None
                    )
                    if isinstance(decorator, ast.Call)
                    else tuple()
                )
                decorator_facts.append(
                    SourceDecorator(
                        name=decorator_name,
                        args=tuple(args_text),
                        kwargs=tuple(kwargs_text),
                        range=_node_range(self.path, decorator, node.lineno, node.col_offset),
                        name_range=_node_range(
                            self.path, decorator_name_node, node.lineno, node.col_offset
                        ),
                        option_ranges=option_ranges,
                        watch_targets=(
                            _watch_targets(
                                self.path, self.source, decorator, node.lineno, node.col_offset
                            )
                            if decorator_name == "watch"
                            else ()
                        ),
                    )
                )

        if node.name in VERB_NAMES:
            # `def get(...)` is served as GET: the method name is the decorator.
            verb_range = _definition_name_range(self.path, self._lines, node) or _node_range(
                self.path, node, node.lineno, node.col_offset
            )
            decorator_facts.append(
                SourceDecorator(
                    name=node.name.upper(),
                    args=tuple(),
                    kwargs=tuple(),
                    range=verb_range,
                    name_range=verb_range,
                    route=None,
                )
            )

        return SourceMethod(
            name=node.name,
            args=tuple(args),
            arg_annotations=tuple(annotations),
            arg_defaults=tuple(parameter_defaults),
            arg_ranges=tuple(arg_ranges),
            annotation_ranges=tuple(annotation_ranges),
            decorators=tuple(decorator_facts),
            range=SourceRange(
                path=self.path,
                start_line=node.lineno,
                start_col=node.col_offset,
                end_line=node.end_lineno
                if hasattr(node, "end_lineno") and node.end_lineno is not None
                else node.lineno,
                end_col=node.end_col_offset
                if hasattr(node, "end_col_offset") and node.end_col_offset is not None
                else node.col_offset,
            ),
            returns=return_annotation,
            name_range=_definition_name_range(self.path, self._lines, node),
            header_end_line=_header_end_line(self._lines, node),
            local_constructors=tuple(
                (statement.targets[0].id, statement.value.func.id)
                for statement in ast.walk(node)
                if isinstance(statement, ast.Assign)
                and len(statement.targets) == 1
                and isinstance(statement.targets[0], ast.Name)
                and isinstance(statement.value, ast.Call)
                and isinstance(statement.value.func, ast.Name)
            ),
            body_references=tuple(body_refs),
            model_name=model_name,
        )

    def _record_stack_call(
        self,
        call: ast.Call,
        fallback_line: int,
        fallback_col: int,
        node: ast.AST,
    ) -> None:
        func_name = _expr_name(call.func)
        if not func_name or not _is_known_name(func_name, self._known_stack_symbols):
            return

        args = tuple(
            _expression_fact(self.path, arg, fallback_line, fallback_col) for arg in call.args
        )
        plugin_entry_list: list[SourceExpression] = []
        for kw in call.keywords:
            if kw.arg == "plugins" and isinstance(kw.value, (ast.List, ast.Tuple)):
                for entry in kw.value.elts:
                    plugin_entry_list.append(
                        _expression_fact(self.path, entry, fallback_line, fallback_col)
                    )
        plugin_entries = tuple(plugin_entry_list)
        keyword_pairs = tuple(
            (kw.arg, _literal_node_text(kw.value)) for kw in call.keywords if kw.arg is not None
        )
        self.stack_calls.append(
            SourceStackCall(
                name=_expr_text(call.func) or "Stack",
                raw_arguments=args,
                plugin_arguments=plugin_entries,
                keywords=keyword_pairs,
                has_model_plugins=any(kw.arg == "model_plugins" for kw in call.keywords),
                model_plugins_range=next(
                    (
                        _keyword_name_range(self.path, kw, fallback_line, fallback_col)
                        for kw in call.keywords
                        if kw.arg == "model_plugins"
                    ),
                    None,
                ),
                name_range=_node_range(self.path, call.func, fallback_line, fallback_col),
                range=SourceRange(
                    path=self.path,
                    start_line=getattr(call, "lineno", fallback_line),
                    start_col=getattr(call, "col_offset", fallback_col),
                    end_line=getattr(call, "end_lineno", fallback_line),
                    end_col=getattr(call, "end_col_offset", fallback_col),
                ),
            )
        )
        self._record_inline_plugin_calls(call)

    def _record_inline_plugin_calls(self, call: ast.Call) -> None:
        for kw in call.keywords:
            if kw.arg != "plugins" or not isinstance(kw.value, (ast.List, ast.Tuple)):
                continue
            for entry in kw.value.elts:
                if class_name := _class_name(entry):
                    entry_range = _node_range(self.path, entry, call.lineno, call.col_offset)
                    self.plugin_classes.append((class_name, entry_range))
                if not isinstance(entry, ast.Call):
                    continue
                plugin_name = _expr_name(entry.func)
                if not plugin_name:
                    continue
                arg_names: list[str] = []
                for positional_arg in entry.args:
                    if isinstance(positional_arg, ast.Name):
                        arg_names.append(positional_arg.id)
                for keyword_arg in entry.keywords:
                    if keyword_arg.arg:
                        arg_names.append(keyword_arg.arg)

                    if keyword_arg.arg is not None:
                        self.plugin_options.append(
                            SourcePluginOption(
                                plugin_name=plugin_name,
                                option_name=keyword_arg.arg,
                                call_range=SourceRange(
                                    path=self.path,
                                    start_line=getattr(entry, "lineno", call.lineno),
                                    start_col=getattr(entry, "col_offset", call.col_offset),
                                    end_line=getattr(
                                        entry, "end_lineno", getattr(entry, "lineno", call.lineno)
                                    ),
                                    end_col=getattr(
                                        entry,
                                        "end_col_offset",
                                        getattr(entry, "col_offset", call.col_offset),
                                    ),
                                ),
                                value_range=_node_range(
                                    self.path,
                                    keyword_arg.value,
                                    call.lineno,
                                    call.col_offset,
                                ),
                                range=_keyword_name_range(
                                    self.path, keyword_arg, call.lineno, call.col_offset
                                ),
                            )
                        )

                self.plugin_calls.append(
                    (
                        plugin_name,
                        tuple(arg_names),
                        SourceRange(
                            path=self.path,
                            start_line=getattr(entry, "lineno", call.lineno),
                            start_col=getattr(entry, "col_offset", call.col_offset),
                            end_line=getattr(
                                entry, "end_lineno", getattr(entry, "lineno", call.lineno)
                            ),
                            end_col=getattr(
                                entry,
                                "end_col_offset",
                                getattr(entry, "col_offset", call.col_offset),
                            ),
                        ),
                    )
                )

    def visit_Call(self, node: ast.Call) -> None:
        self._record_endpoint_dictionaries(node)
        self._record_app_call(node)
        self.generic_visit(node)

    def _record_app_call(self, call: ast.Call) -> None:
        func = call.func
        is_application = (
            isinstance(func, ast.Name) and self.imports.get(func.id) == _APPLICATION_CALL
        ) or (
            isinstance(func, ast.Attribute)
            and func.attr == _APPLICATION_CALL
            and isinstance(func.value, ast.Name)
            and self.module_aliases.get(func.value.id) == "stackemic"
        )
        if not is_application:
            return
        stacks_value = next(
            (keyword.value for keyword in call.keywords if keyword.arg == "stacks"), None
        )
        stacks = (
            tuple(name for item in stacks_value.elts if (name := _expr_text(item)))
            if isinstance(stacks_value, (ast.List, ast.Tuple))
            else ()
        )
        name_node = func.attr if isinstance(func, ast.Attribute) else func
        self.app_calls.append(
            SourceAppCall(
                range=_node_range(self.path, call, call.lineno, call.col_offset),
                name_range=(
                    SourceRange(
                        path=self.path,
                        start_line=func.end_lineno or call.lineno,
                        start_col=(func.end_col_offset or 0) - len(_APPLICATION_CALL),
                        end_line=func.end_lineno or call.lineno,
                        end_col=func.end_col_offset or 0,
                    )
                    if isinstance(name_node, str)
                    else _node_range(self.path, func, call.lineno, call.col_offset)
                ),
                stacks=stacks,
                stacks_range=(
                    _node_range(self.path, stacks_value, call.lineno, call.col_offset)
                    if stacks_value is not None
                    else None
                ),
                plugins=tuple(
                    (name, _node_range(self.path, plugin, call.lineno, call.col_offset))
                    for keyword in call.keywords
                    if keyword.arg == "plugins" and isinstance(keyword.value, (ast.List, ast.Tuple))
                    for entry in keyword.value.elts
                    if (plugin := entry.func if isinstance(entry, ast.Call) else entry)
                    and (name := _class_name(plugin))
                ),
            )
        )

    def _record_endpoint_dictionaries(self, call: ast.Call) -> None:
        func = call.func
        if not (isinstance(func, ast.Attribute) and isinstance(func.value, ast.Attribute)):
            return
        adapter = _ENDPOINT_ACCESSORS.get((func.value.attr, func.attr))
        if adapter is None:
            return
        if adapter == "mcp":
            self.mcp_servers.append(mcp_server_call(self.path, call))
        values: dict[str, ast.AST] = {
            kw.arg: kw.value for kw in call.keywords if kw.arg in _ENDPOINT_LAYERS
        }
        if len(call.args) > 1:
            values.setdefault("endpoints", call.args[1])
        for layer, value in values.items():
            for options in _option_dictionaries(value):
                keys = tuple(
                    SourceDictionaryKey(
                        name=key.value,
                        range=_node_range(self.path, key, key.lineno, key.col_offset),
                    )
                    for key in options.keys
                    if isinstance(key, ast.Constant) and isinstance(key.value, str)
                )
                self.endpoint_dictionaries.append(
                    SourceEndpointDictionary(
                        adapter=adapter,
                        layer=layer,  # type: ignore[arg-type]
                        keys=keys,
                        range=_node_range(self.path, options, options.lineno, options.col_offset),
                    )
                )

    def visit_Assign(self, node: ast.Assign) -> None:
        # module-level Stack(...) assignments
        if isinstance(node.value, ast.Call):
            self._record_stack_call(node.value, node.lineno, node.col_offset, node)

        if isinstance(node.value, ast.Call) and isinstance(node.value.func, ast.Name):
            plugin_name = node.value.func.id
            if plugin_name in {plugin.name for plugin in self.plugins}:
                arg_names: list[str] = []
                for keyword_arg in node.value.keywords:
                    if keyword_arg.arg:
                        arg_names.append(keyword_arg.arg)
                    if keyword_arg.arg is not None:
                        self.plugin_options.append(
                            SourcePluginOption(
                                plugin_name=plugin_name,
                                option_name=keyword_arg.arg,
                                call_range=SourceRange(
                                    path=self.path,
                                    start_line=node.lineno,
                                    start_col=node.col_offset,
                                    end_line=getattr(node.value, "end_lineno", node.lineno),
                                    end_col=getattr(node.value, "end_col_offset", node.col_offset),
                                ),
                                value_range=_node_range(
                                    self.path,
                                    keyword_arg.value,
                                    node.lineno,
                                    node.col_offset,
                                ),
                                range=_keyword_name_range(
                                    self.path, keyword_arg, node.lineno, node.col_offset
                                ),
                            )
                        )
                for positional_arg in node.value.args:
                    if isinstance(positional_arg, ast.Name):
                        arg_names.append(positional_arg.id)
                self.plugin_calls.append(
                    (
                        plugin_name,
                        tuple(arg_names),
                        SourceRange(
                            path=self.path,
                            start_line=node.lineno,
                            start_col=node.col_offset,
                            end_line=getattr(node.value, "end_lineno", node.lineno),
                            end_col=getattr(node.value, "end_col_offset", node.col_offset),
                        ),
                    )
                )

        self.generic_visit(node)

    def to_facts(self) -> SourceIndex:
        return SourceIndex(
            path=self.path,
            models=tuple(model for model, _ in self.model_facts),
            stack_calls=tuple(self.stack_calls),
            plugins=tuple(self.plugins),
            plugin_calls=tuple(self.plugin_calls),
            plugin_classes=tuple(self.plugin_classes),
            plugin_options=tuple(self.plugin_options),
            imports=tuple(self.source_imports),
            annotation_aliases=tuple(self.annotation_aliases),
            endpoint_dictionaries=tuple(self.endpoint_dictionaries),
            app_calls=tuple(self.app_calls),
            mcp_servers=tuple(self.mcp_servers),
        )
