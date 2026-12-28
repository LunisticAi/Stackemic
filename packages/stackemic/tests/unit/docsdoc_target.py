"""Assertions for the explicitly configured Website Docsdoc output."""

# Docsdoc resolves a path that leaves the project from the main checkout, also in a linked worktree,
# and {docs_version} from workflow.docs_version: one Website folder per docs version.
WEBSITE_OUTPUT_PATH = "../Website/sites/stackemic/content/pages/en/docs/v{docs_version}"
# One Website changelog folder: each released version of .docsdoc/changelog/releases/ is one page.
WEBSITE_CHANGELOG_OUTPUT_PATH = "../Website/sites/stackemic/content/pages/en/changelog"


def approved_website_output_path(value: str) -> str:
    """Check that the configured target is the Website folder, without a path of one computer."""
    assert value == WEBSITE_OUTPUT_PATH
    return value
