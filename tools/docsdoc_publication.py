"""Stackemic-owned metadata mapping for published Website documentation."""

from __future__ import annotations

from collections.abc import Iterable
from pathlib import Path
from typing import Any

import yaml


def _is_published_website_document(document: Any) -> bool:
    frontmatter = document.frontmatter
    return bool(
        document.target.format == "mdx"
        and frontmatter.get("type") == "docs"
        and isinstance(frontmatter.get("docsVersion"), str)
        and bool(frontmatter.get("docsVersion"))
        and frontmatter.get("status") == "published"
    )


def _geo_metadata(title: str) -> dict[str, object]:
    # The claim is about the page itself, so it has no proofUrl: Website derives
    # the page URL from the route and the configured site origin.
    return {
        "summary": f"Canonical Stackemic documentation for {title}.",
        "entityType": "TechArticle",
        "topics": ["Stackemic", "application development"],
        "audiences": ["developers"],
        "crawlPriority": "secondary",
        "canonicalClaims": [
            {
                "claim": f"This page is the canonical Stackemic documentation for {title}.",
            }
        ],
    }


# The open release record has no version yet, and the Website accepts only released versions.
OPEN_RELEASE_TEMPLATE_ID = "changelog/releases/unreleased"


def _is_published_website_changelog(document: Any) -> bool:
    frontmatter = document.frontmatter
    return bool(
        document.target.format == "mdx"
        and frontmatter.get("type") == "changelog"
        and frontmatter.get("status") == "published"
    )


def _release_date(record: Path) -> str:
    """The ``date`` of a release record: Docsdoc gives it to no frontmatter field."""

    _, header, _body = record.read_text(encoding="utf-8").split("---\n", 2)
    date = (yaml.safe_load(header) or {}).get("date")
    if date is None:
        raise ValueError(f"Release record {record.name!r} requires date")
    return date.isoformat() if hasattr(date, "isoformat") else str(date)


def _changelog_geo_metadata(version: str) -> dict[str, object]:
    return {
        "summary": f"Release notes of Stackemic {version}.",
        "entityType": "TechArticle",
        "topics": ["Stackemic", "release notes"],
        "audiences": ["developers"],
        "crawlPriority": "secondary",
        "canonicalClaims": [
            {"claim": f"This page is the canonical list of changes in Stackemic {version}."}
        ],
    }


def _write_header(document: Any, frontmatter: dict[str, object]) -> None:
    rendered = yaml.safe_dump(frontmatter, sort_keys=False, allow_unicode=True).strip()
    document.body = f"---\n{rendered}\n---\n\n{document.body}"
    document.frontmatter.clear()


def _apply_changelog_metadata(document: Any) -> None:
    if document.template.template_id == OPEN_RELEASE_TEMPLATE_ID:
        document.skip = True
        return
    for key in ("title", "version"):
        value = document.frontmatter.get(key)
        if not isinstance(value, str) or not value.strip():
            raise ValueError(
                f"Published Stackemic release {document.output_rel_path!r} requires {key}"
            )
    version = document.frontmatter["version"].strip()
    pub_date = _release_date(Path(document.template.template_path))
    _write_header(
        document,
        {**document.frontmatter, "pubDate": pub_date, "geo": _changelog_geo_metadata(version)},
    )


def apply_stackemic_website_metadata(documents: Iterable[Any]) -> None:
    """Add Website publication metadata to each published Stackemic MDX document.

    Docs pages get ``geo``. Changelog pages get ``pubDate`` from their release
    record and ``geo``; the open release record is skipped.

    Docsdoc dispatch hooks currently reject nested mappings in ``document.frontmatter``.
    The mapper therefore emits the complete YAML header as document body content and
    clears the scalar-only transport mapping before Docsdoc serializes the document.
    """

    for document in documents:
        if _is_published_website_changelog(document):
            _apply_changelog_metadata(document)
            continue
        if not _is_published_website_document(document):
            continue
        title = document.frontmatter.get("title")
        if not isinstance(title, str) or not title.strip():
            raise ValueError(
                f"Published Stackemic document {document.output_rel_path!r} requires title"
            )
        _write_header(document, {**document.frontmatter, "geo": _geo_metadata(title.strip())})
