"""Map Stackemic documentation to its published Website contract."""

import importlib.util
import re
from pathlib import Path

from docsdoc.hooks import hook

MAPPER_PATH = Path(__file__).resolve().parents[2] / "tools/docsdoc_publication.py"
MAPPER_SPEC = importlib.util.spec_from_file_location("stackemic_docsdoc_publication", MAPPER_PATH)
if MAPPER_SPEC is None or MAPPER_SPEC.loader is None:
    raise RuntimeError(f"Cannot load Stackemic publication mapper from {MAPPER_PATH}")
MAPPER = importlib.util.module_from_spec(MAPPER_SPEC)
MAPPER_SPEC.loader.exec_module(MAPPER)


# The Website publishes user and contributor docs, but not the internal
# repository operations (CI, releasing, recovery, postmortems, documentation
# authoring, repository instructions). They stay in the repository docs.
# One Website folder per docs version: sites/stackemic/content/pages/en/docs/v<docs version>.
WEBSITE_DOCS_ROOT = re.compile(r"(?:^|/)sites/stackemic/content/pages/en/docs/v[^/]+$")
INTERNAL_OPERATIONS_PREFIX = "developer/03-operations/"


def _is_website_target(doc):
    return WEBSITE_DOCS_ROOT.search(str(doc.target.path).replace("\\", "/").rstrip("/")) is not None


def keep_operations_off_the_website(docs):
    """Skip the internal operations pages for the Website. No published page links to them."""

    for doc in docs:
        if not _is_website_target(doc):
            continue
        if doc.template.template_id.startswith(INTERNAL_OPERATIONS_PREFIX):
            doc.skip = True


@hook()
def dispatch(ctx):
    """Add required Stackemic publication metadata before Docsdoc writes MDX."""

    keep_operations_off_the_website(ctx.docs)
    MAPPER.apply_stackemic_website_metadata(ctx.docs)
