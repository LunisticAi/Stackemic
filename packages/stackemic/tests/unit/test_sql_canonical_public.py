from __future__ import annotations

import pytest
from stackemic.databases import sql_canonical
from stackemic.databases.sql_canonical import canonicalize_sql_predicate, sql_tokens


def test_sql_tokens_split_words_quotes_and_symbols() -> None:
    assert sql_tokens('CREATE TABLE "a b" (id INTEGER)') == [
        ("word", "CREATE"),
        ("word", "TABLE"),
        ("quoted", '"a b"'),
        ("symbol", "("),
        ("word", "id"),
        ("word", "INTEGER"),
        ("symbol", ")"),
    ]


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("(Length(value) > 0)", "length ( value ) > 0"),
        ("A  AND  b", "a and b"),
        ("(a) AND (b)", "( a ) and ( b )"),
        ("name = 'Keep Case'", "name = 'Keep Case'"),
    ],
)
def test_canonicalize_sql_predicate_lowercases_words_only(raw: str, expected: str) -> None:
    assert canonicalize_sql_predicate(raw) == expected


def test_only_the_predicate_canonicalizer_and_its_tokenizer_are_public() -> None:
    assert sorted(sql_canonical.__all__) == [
        "SqlToken",
        "SqlTokenKind",
        "canonicalize_sql_predicate",
        "sql_tokens",
    ]
    for name in ("table_body_bounds", "split_table_clauses", "unquote_identifier"):
        assert not hasattr(sql_canonical, name)
