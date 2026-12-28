"""Full-text search with SQLite FTS5 and BM25."""

from __future__ import annotations

import re
import sqlite3
from collections.abc import Iterable, Mapping
from typing import Any

from stackemic.vectors.backend import VectorError, VectorSearchError

from .store import SecondaryIndex, StoredIndex

RRF_K = 60
_WORD = re.compile(r"[^\W_]+")
# The options that both backends know, with the only values that FTS5 supports here.
_FIXED_OPTIONS: dict[str, tuple[Any, ...]] = {
    "base_tokenizer": ("simple",),
    "language": ("English",),
    "lower_case": (True,),
    "remove_stop_words": (False, None),
    "with_position": (False, True),
}


def tokenizer(options: Mapping[str, Any]) -> str:
    """The FTS5 tokenizer for the declared index options."""

    for name, value in options.items():
        if name in {"stem", "ascii_folding"}:
            supported = isinstance(value, bool)
        else:
            supported = name in _FIXED_OPTIONS and value in _FIXED_OPTIONS[name]
        if not supported:
            raise VectorError(f"SQLite full-text indexes do not support {name}={value!r}")
    folding = 2 if options.get("ascii_folding", True) else 0
    stem = "porter " if options.get("stem", False) else ""
    return f"{stem}unicode61 remove_diacritics {folding}"


def create(
    connection: sqlite3.Connection, index: StoredIndex, entry: SecondaryIndex, tokenize: str
) -> None:
    table, column = index.physical(entry), index.column(entry.field)
    connection.execute(
        f"CREATE VIRTUAL TABLE {table} USING fts5({column}, content='{index.rows}',"
        f" content_rowid='pk', tokenize='{tokenize}')"
    )
    connection.execute(
        f"INSERT INTO {table}(rowid, {column}) SELECT pk, {column} FROM {index.rows}"
        f" WHERE _to IS NULL AND {column} IS NOT NULL"
    )


def add(connection: sqlite3.Connection, index: StoredIndex, first: int, last: int) -> None:
    """Index the rows that a write added."""

    for entry in index.full_text:
        table, column = index.physical(entry), index.column(entry.field)
        connection.execute(
            f"INSERT INTO {table}(rowid, {column}) SELECT pk, {column} FROM {index.rows}"
            f" WHERE pk BETWEEN ? AND ? AND {column} IS NOT NULL",
            (first, last),
        )


def remove(connection: sqlite3.Connection, index: StoredIndex, keys: Iterable[int]) -> None:
    """Remove the rows that a write ends. FTS5 needs the text that it indexed."""

    parameters = [(key,) for key in keys]
    for entry in index.full_text:
        table, column = index.physical(entry), index.column(entry.field)
        connection.executemany(
            f"INSERT INTO {table}({table}, rowid, {column}) SELECT 'delete', pk, {column}"
            f" FROM {index.rows} WHERE pk = ? AND {column} IS NOT NULL",
            parameters,
        )


def search(
    connection: sqlite3.Connection,
    index: StoredIndex,
    *,
    text: str,
    field: str | None,
    limit: int,
    condition: str,
    values: tuple[Any, ...],
) -> list[tuple[int, float]]:
    """The best rows for any word of ``text``, with their BM25 relevance."""

    entry = _entry(index, field)
    words = _WORD.findall(text)
    if not words:
        return []
    table = index.physical(entry)
    rows = connection.execute(
        f"SELECT r.pk, -bm25({table}) AS relevance FROM {table} JOIN {index.rows} r"
        f" ON r.pk = {table}.rowid WHERE {table} MATCH ? AND r._to IS NULL"
        + (f" AND {condition}" if condition else "")
        + " ORDER BY relevance DESC, r.pk LIMIT ?",
        (" OR ".join(f'"{word}"' for word in words), *values, limit),
    )
    return [(int(key), max(0.0, float(relevance))) for key, relevance in rows]


def fuse(rankings: Iterable[Iterable[int]]) -> list[tuple[int, float]]:
    """Reciprocal rank fusion, with the constant that LanceDB uses."""

    scores: dict[int, float] = {}
    for ranking in rankings:
        for rank, key in enumerate(ranking, 1):
            scores[key] = scores.get(key, 0.0) + 1.0 / (RRF_K + rank)
    return sorted(scores.items(), key=lambda item: (-item[1], item[0]))


def _entry(index: StoredIndex, field: str | None) -> SecondaryIndex:
    entries = [entry for entry in index.full_text if field is None or entry.field == field]
    if len(entries) == 1:
        return entries[0]
    if entries:
        raise VectorSearchError(
            f"Vector index '{index.name}' has several full-text fields; name one in the query"
        )
    raise VectorSearchError(
        f"Vector index '{index.name}' has no full-text index"
        + (f" on field '{field}'" if field else "")
        + "; declare __vector__['fts']"
    )


__all__ = ["add", "create", "fuse", "remove", "search", "tokenizer"]
