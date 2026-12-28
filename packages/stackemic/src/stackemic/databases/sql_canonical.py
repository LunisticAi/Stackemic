"""SQLite SQL tokenizer and expression canonicalization."""

from __future__ import annotations

from typing import Any, Literal

_QUOTES = {"'", '"', "`"}
_MULTI_CHARACTER_OPERATORS = (
    "->>",
    "||",
    "<<",
    ">>",
    "<=",
    ">=",
    "==",
    "!=",
    "<>",
    "->",
)
SqlTokenKind = Literal["comment", "quoted", "word", "symbol"]
SqlToken = tuple[SqlTokenKind, str]


def _quoted_token(raw: str, start: int) -> tuple[str, int]:
    opening = raw[start]
    closing = "]" if opening == "[" else opening
    output = [opening]
    index = start + 1
    while index < len(raw):
        character = raw[index]
        output.append(character)
        if character == closing:
            if index + 1 < len(raw) and raw[index + 1] == closing:
                index += 1
                output.append(raw[index])
            else:
                return "".join(output), index + 1
        index += 1
    return "".join(output), index


def sql_tokens(value: Any) -> list[SqlToken]:
    raw = str(value if value is not None else "").strip()
    tokens: list[SqlToken] = []
    index = 0
    while index < len(raw):
        character = raw[index]
        if character.isspace():
            index += 1
            continue
        if raw.startswith("--", index):
            end = raw.find("\n", index)
            end = len(raw) if end < 0 else end + 1
            tokens.append(("comment", raw[index:end]))
            index = end
            continue
        if raw.startswith("/*", index):
            end = raw.find("*/", index + 2)
            end = len(raw) if end < 0 else end + 2
            tokens.append(("comment", raw[index:end]))
            index = end
            continue
        if character in _QUOTES or character == "[":
            quoted, index = _quoted_token(raw, index)
            tokens.append(("quoted", quoted))
            continue
        if character.isalnum() or character in {"_", "$"}:
            end = index + 1
            while end < len(raw) and (raw[end].isalnum() or raw[end] in {"_", "$"}):
                end += 1
            tokens.append(("word", raw[index:end]))
            index = end
            continue
        operator = next(
            (
                candidate
                for candidate in _MULTI_CHARACTER_OPERATORS
                if raw.startswith(candidate, index)
            ),
            None,
        )
        if operator is not None:
            tokens.append(("symbol", operator))
            index += len(operator)
            continue
        tokens.append(("symbol", character))
        index += 1
    return tokens


def _strip_outer_parenthesis_tokens(tokens: list[SqlToken]) -> list[SqlToken]:
    normalized = tokens
    while (
        len(normalized) >= 2
        and normalized[0] == ("symbol", "(")
        and normalized[-1] == ("symbol", ")")
    ):
        depth = 0
        wraps_all = True
        for index, token in enumerate(normalized):
            if token == ("symbol", "("):
                depth += 1
            elif token == ("symbol", ")"):
                depth -= 1
                if depth == 0 and index != len(normalized) - 1:
                    wraps_all = False
                    break
                if depth < 0:
                    wraps_all = False
                    break
        if not wraps_all or depth != 0:
            break
        normalized = normalized[1:-1]
    return normalized


def canonicalize_sql_predicate(value: Any) -> str:
    """Compare predicates case-insensitively without merging SQL tokens."""

    tokens = _strip_outer_parenthesis_tokens(sql_tokens(value))
    return " ".join(token.lower() if kind == "word" else token for kind, token in tokens)


__all__ = [
    "SqlToken",
    "SqlTokenKind",
    "canonicalize_sql_predicate",
    "sql_tokens",
]
