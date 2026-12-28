from __future__ import annotations

from .method_contracts import MethodContract
from .reconciled_types import ReconciledDocument, ReconciledEndpoint, ReconciledModel
from .source_types import SourceMethod, SourceRange
from .types import SemanticToken


def _session_reference_name(reference_name: str) -> bool:
    return reference_name.startswith("Session")


def _endpoint_for_method(
    document: ReconciledDocument, model: ReconciledModel, method: SourceMethod
) -> ReconciledEndpoint | None:
    for endpoint in document.endpoints:
        if endpoint.source == method and endpoint.model_name == model.metadata_name:
            return endpoint
    return None


def _method_tokens(
    method: SourceMethod, endpoint: ReconciledEndpoint | None
) -> list[tuple[SourceRange, tuple[str, ...], str]]:
    if method.name_range is None:
        return []
    mods: tuple[str, ...] = ("stackemic",)
    if endpoint is not None and endpoint.metadata is None:
        mods = ("stackemic", "missingMetadata")
    elif endpoint is not None and endpoint.metadata is not None:
        mods = ("stackemic", "metadata")
    return [
        (method.name_range, mods, "function"),
    ]


def _contract_for_method(
    document: ReconciledDocument, model: ReconciledModel, method: SourceMethod
) -> MethodContract | None:
    for contract in document.method_contracts:
        if contract.source == method and contract.model_name == model.metadata_name:
            return contract
    return None


def _contract_tokens(contract: MethodContract | None) -> list[SemanticToken]:
    if contract is None or contract.source is None:
        return []
    tokens: list[SemanticToken] = []
    method_mods = ["stackemic"]
    if contract.metadata is None:
        method_mods.append("missingMetadata")
    else:
        method_mods.append("metadata")
    if contract.source.name_range is not None:
        tokens.append(
            SemanticToken(
                range=contract.source.name_range,
                token_type="function",
                modifiers=tuple(method_mods),
            )
        )
    for param in contract.parameters:
        if param.role == "field":
            tokens.append(
                SemanticToken(
                    range=param.range,
                    token_type="parameter",
                    modifiers=("stackemic", "fieldParam"),
                )
            )
        elif param.role == "external":
            tokens.append(
                SemanticToken(
                    range=param.range,
                    token_type="parameter",
                    modifiers=("stackemic", "externalParam"),
                )
            )
    return tokens


def _model_tokens(
    document: ReconciledDocument, model: ReconciledModel
) -> tuple[SemanticToken, ...]:
    tokens: list[SemanticToken] = []
    if model.source and model.source.name_range is not None:
        model_mods: tuple[str, ...] = ("stackemic",)
        if model.metadata is None:
            model_mods = ("stackemic", "missingMetadata")
        else:
            model_mods = ("stackemic", "metadata")
        tokens.append(
            SemanticToken(
                range=model.source.name_range,
                token_type="class",
                modifiers=model_mods,
            )
        )

    for field in model.fields:
        if field.source is None:
            continue
        tokens.append(
            SemanticToken(
                range=field.source.range,
                token_type="property",
                modifiers=("stackemic", "metadata")
                if field.metadata
                else ("stackemic", "missingMetadata"),
            )
        )

    for magic in model.source.magic if model.source else ():
        tokens.append(
            SemanticToken(
                range=magic.range,
                token_type="variable",
                modifiers=("stackemic", "metadata")
                if model.metadata
                else ("stackemic", "missingMetadata"),
            )
        )

    for method in model.source.methods if model.source else ():
        endpoint = _endpoint_for_method(document, model, method)
        contract = _contract_for_method(document, model, method)
        if contract is None:
            for token_range, modifiers, token_type in _method_tokens(method, endpoint):
                tokens.append(
                    SemanticToken(
                        range=token_range,
                        token_type=token_type,
                        modifiers=modifiers,
                    )
                )
        else:
            tokens.extend(_contract_tokens(contract))
        for decorator in method.decorators:
            if decorator.route_range is not None:
                tokens.append(
                    SemanticToken(
                        range=decorator.route_range,
                        token_type="string",
                        modifiers=(
                            "stackemic",
                            "metadata"
                            if endpoint is not None and endpoint.metadata is not None
                            else "missingMetadata",
                        ),
                    )
                )
            if decorator.name_range:
                tokens.append(
                    SemanticToken(
                        range=decorator.name_range,
                        token_type="function",
                        modifiers=("stackemic", "policy"),
                    )
                )
                for option in decorator.option_ranges:
                    metadata_state = (
                        "metadata"
                        if endpoint is not None and endpoint.metadata is not None
                        else "missingMetadata"
                    )
                    if option.name == "policies":
                        option_token = SemanticToken(
                            range=option.value_range,
                            token_type="variable",
                            modifiers=("stackemic", "policy"),
                        )
                    else:
                        option_token = SemanticToken(
                            range=option.value_range,
                            token_type="parameter",
                            modifiers=("stackemic", metadata_state),
                        )
                    tokens.append(option_token)

        for reference in method.body_references:
            # Only bare-name references cover exactly the `Session` identifier;
            # attribute and call references span whole expressions.
            if reference.kind == "name" and _session_reference_name(reference.name):
                tokens.append(
                    SemanticToken(
                        range=reference.range,
                        token_type="variable",
                        modifiers=(
                            "stackemic",
                            "metadata"
                            if endpoint is not None and endpoint.metadata is not None
                            else "missingMetadata",
                        ),
                    )
                )
    return tuple(tokens)


def _plugin_option_tokens(document: ReconciledDocument) -> tuple[SemanticToken, ...]:
    tokens: list[SemanticToken] = []
    for option in document.plugin_options:
        tokens.append(
            SemanticToken(
                range=option.range,
                token_type="parameter",
                modifiers=("stackemic", "plugin"),
            )
        )
    return tuple(tokens)


def _stack_tokens(document: ReconciledDocument) -> tuple[SemanticToken, ...]:
    tokens: list[SemanticToken] = []
    for stack_call in document.source.stack_calls:
        if stack_call.name_range is None:
            continue
        tokens.append(
            SemanticToken(
                range=stack_call.name_range,
                token_type="class",
                modifiers=("stackemic", "plugin"),
            )
        )
    return tuple(tokens)


def _editor_tokens(tokens: list[SemanticToken]) -> tuple[SemanticToken, ...]:
    """Order tokens for the editor: single-line, non-empty, sorted, and disjoint.

    Editors require semantic tokens in document order without overlap. When two
    facts cover the same text, the first one in builder order wins.
    """
    ranked = sorted(
        (
            (token.range.start_line, token.range.start_col, index, token)
            for index, token in enumerate(tokens)
            if token.range.start_line == token.range.end_line
            and token.range.end_col > token.range.start_col
        ),
        key=lambda item: item[:3],
    )
    ordered: list[SemanticToken] = []
    for line, start, _index, token in ranked:
        previous = ordered[-1].range if ordered else None
        if previous is not None and previous.start_line == line and start < previous.end_col:
            continue
        ordered.append(token)
    return tuple(ordered)


def semantic_tokens_for_result(document: ReconciledDocument) -> tuple[SemanticToken, ...]:
    tokens: list[SemanticToken] = []
    for model in document.models:
        tokens.extend(_model_tokens(document, model))
    tokens.extend(_plugin_option_tokens(document))
    tokens.extend(_stack_tokens(document))
    return _editor_tokens(tokens)
