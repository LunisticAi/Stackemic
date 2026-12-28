from __future__ import annotations

import importlib.util
import json
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[4]


def _publication_mapper():
    path = ROOT / "tools/docsdoc_publication.py"
    spec = importlib.util.spec_from_file_location("docsdoc_publication", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _document(
    *, format: str = "mdx", status: str = "published", docs_version: str | None = "v0.3"
) -> SimpleNamespace:
    return SimpleNamespace(
        target=SimpleNamespace(format=format),
        template=SimpleNamespace(title="Build a Stackemic application"),
        output_rel_path="02-tutorial/01-first-app.mdx",
        frontmatter={
            "type": "docs",
            **({"docsVersion": docs_version} if docs_version is not None else {}),
            "title": "Build a Stackemic application",
            "sidebarTitle": "Build a Stackemic application",
            "translationId": "stackemic-user-tutorial-first-app",
            "status": status,
        },
        body="# Build a Stackemic application\n\nCreate and run one application.\n",
    )


def _split_frontmatter(source: str) -> tuple[dict[str, object], str]:
    assert source.startswith("---\n")
    _, raw, body = source.split("---\n", 2)
    parsed = yaml.safe_load(raw)
    assert isinstance(parsed, dict)
    return parsed, body.lstrip("\n")


def test_published_website_docs_receive_valid_geo_frontmatter() -> None:
    mapper = _publication_mapper()
    document = _document()
    original_body = document.body

    mapper.apply_stackemic_website_metadata([document])

    frontmatter, body = _split_frontmatter(document.body)
    assert document.frontmatter == {}
    assert body == original_body
    assert frontmatter["title"] == "Build a Stackemic application"
    assert frontmatter["status"] == "published"
    assert frontmatter["geo"] == {
        "summary": "Canonical Stackemic documentation for Build a Stackemic application.",
        "entityType": "TechArticle",
        "topics": ["Stackemic", "application development"],
        "audiences": ["developers"],
        "crawlPriority": "secondary",
        "canonicalClaims": [
            {
                "claim": (
                    "This page is the canonical Stackemic documentation for "
                    "Build a Stackemic application."
                ),
            }
        ],
    }


def test_published_website_docs_do_not_author_a_page_url() -> None:
    """Website derives the page URL from the route and the site config.

    A claim about the page itself has no proofUrl, so a domain change in the
    Website config needs no Stackemic change and no new dispatch.
    """
    mapper = _publication_mapper()
    document = _document()

    mapper.apply_stackemic_website_metadata([document])

    frontmatter, _ = _split_frontmatter(document.body)
    geo = frontmatter["geo"]
    assert isinstance(geo, dict)
    assert all("proofUrl" not in claim for claim in geo["canonicalClaims"])
    assert "citations" not in geo
    assert "://" not in yaml.safe_dump(geo)


def test_publication_mapper_leaves_non_website_outputs_unchanged() -> None:
    mapper = _publication_mapper()
    markdown = _document(format="md")
    draft = _document(status="draft")
    originals = [(dict(document.frontmatter), document.body) for document in (markdown, draft)]

    mapper.apply_stackemic_website_metadata([markdown, draft])

    assert [(document.frontmatter, document.body) for document in (markdown, draft)] == originals


def test_publication_mapper_fails_closed_without_required_identity() -> None:
    mapper = _publication_mapper()
    document = _document()
    document.frontmatter.pop("title")

    with pytest.raises(ValueError, match="title"):
        mapper.apply_stackemic_website_metadata([document])


def test_docsdoc_dispatch_hook_is_enabled_for_publication_mapping() -> None:
    config = json.loads((ROOT / ".docsdoc.json").read_text(encoding="utf-8"))

    assert config["hooks"]["dispatch"] is True
    assert config["security"]["hooks"]["enabled"] is True
    assert config["security"]["hooks"]["max_output_size"] >= 4_194_304
    assert (ROOT / ".docsdoc/hooks/dispatch.py").is_file()


@pytest.mark.parametrize("docs_version", ["v0.3", "v0.10", "v1"])
def test_every_docs_version_receives_geo_frontmatter(docs_version: str) -> None:
    mapper = _publication_mapper()
    document = _document(docs_version=docs_version)

    mapper.apply_stackemic_website_metadata([document])

    frontmatter, _body = _split_frontmatter(document.body)
    assert frontmatter["docsVersion"] == docs_version
    assert "geo" in frontmatter


def test_a_document_without_a_docs_version_is_not_published_metadata() -> None:
    mapper = _publication_mapper()
    document = _document(docs_version=None)
    original_body = document.body

    mapper.apply_stackemic_website_metadata([document])

    assert document.body == original_body


def _release(
    tmp_path: Path,
    *,
    version: str = "0.3.0",
    date: str | None = "2026-12-27",
    format: str = "mdx",
) -> SimpleNamespace:
    """A Website changelog document rendered from one release record."""
    record = tmp_path / ".docsdoc/changelog/releases" / f"{version}.mdx"
    record.parent.mkdir(parents=True, exist_ok=True)
    header = {"version": version, **({"date": date} if date is not None else {}), "items": []}
    record.write_text(
        f"---\n{yaml.safe_dump(header)}---\n\n# Changes in {version}\n", encoding="utf-8"
    )
    return SimpleNamespace(
        target=SimpleNamespace(format=format),
        template=SimpleNamespace(
            template_id=f"changelog/releases/{version}",
            template_path=record,
            title=f"Changes in {version}",
        ),
        output_rel_path=f"{version}.mdx",
        frontmatter={
            "type": "changelog",
            "title": f"Changes in {version}",
            "version": version,
            "translationId": f"stackemic-changelog-{version}",
            "status": "published",
        },
        body=f"# Changes in {version}\n",
        skip=False,
    )


def test_a_published_release_receives_its_date_and_geo(tmp_path: Path) -> None:
    mapper = _publication_mapper()
    document = _release(tmp_path)

    mapper.apply_stackemic_website_metadata([document])

    frontmatter, body = _split_frontmatter(document.body)
    assert document.frontmatter == {}
    assert document.skip is False
    assert body == "# Changes in 0.3.0\n"
    assert frontmatter["type"] == "changelog"
    assert frontmatter["version"] == "0.3.0"
    assert str(frontmatter["pubDate"]) == "2026-12-27"
    geo = frontmatter["geo"]
    assert geo["entityType"] == "TechArticle"
    assert "0.3.0" in geo["summary"]
    assert all(
        "0.3.0" in claim["claim"] and "proofUrl" not in claim for claim in geo["canonicalClaims"]
    )


def test_the_open_release_record_is_not_published(tmp_path: Path) -> None:
    mapper = _publication_mapper()
    document = _release(tmp_path, version="unreleased", date=None)
    original = (dict(document.frontmatter), document.body)

    mapper.apply_stackemic_website_metadata([document])

    assert document.skip is True
    assert (document.frontmatter, document.body) == original


def test_a_release_without_a_date_fails_closed(tmp_path: Path) -> None:
    mapper = _publication_mapper()
    document = _release(tmp_path, date=None)

    with pytest.raises(ValueError, match="0.3.0.mdx"):
        mapper.apply_stackemic_website_metadata([document])


def test_a_markdown_release_is_unchanged(tmp_path: Path) -> None:
    mapper = _publication_mapper()
    document = _release(tmp_path, format="md")
    original = (dict(document.frontmatter), document.body, document.skip)

    mapper.apply_stackemic_website_metadata([document])

    assert (document.frontmatter, document.body, document.skip) == original
