"""CLI entrypoint and public tooling exports."""

from __future__ import annotations

import io
import json
import sys
from contextlib import redirect_stderr
from typing import List, Optional

from .commands.catalog.command import (
    _collect_model_catalog as _collect_model_catalog,
)
from .commands.catalog.command import (
    _collect_stack_catalog as _collect_stack_catalog,
)
from .commands.catalog.command import (
    _generate_openapi as _generate_openapi,
)
from .commands.catalog.command import (
    generate_json_for_stack as generate_json_for_stack,
)
from .commands.catalog.command import (
    generate_markdown_for_stack as generate_markdown_for_stack,
)
from .commands.catalog.command import (
    generate_openapi_document as generate_openapi_document,
)
from .dispatch import dispatch
from .parser import parse_args
from .project import run_in_project


def _migration_argument_error(argv: list[str]) -> dict[str, object]:
    operation = argv[1] if len(argv) > 1 and not argv[1].startswith("-") else ""
    return {
        "code": "migration_arguments_invalid",
        "details": {},
        "message": "Migration arguments are invalid.",
        "operation": operation,
        "outcome": "failed",
    }


def main(argv: Optional[List[str]] = None) -> int:
    """CLI entrypoint. From the console script (``argv`` is ``None``), application commands
    run in the project environment when the current folder belongs to a Stackemic project."""
    if argv is None and (code := run_in_project(sys.argv[1:])) is not None:
        return code
    raw_argv = list(sys.argv[1:] if argv is None else argv)
    structured_migration = (
        bool(raw_argv)
        and raw_argv[0] == "migrate"
        and "--help" not in raw_argv
        and "-h" not in raw_argv
    )
    if structured_migration:
        try:
            with redirect_stderr(io.StringIO()):
                args = parse_args(raw_argv)
        except SystemExit:
            print(
                json.dumps(
                    _migration_argument_error(raw_argv),
                    allow_nan=False,
                    indent=2,
                    sort_keys=True,
                )
            )
            return 2
    else:
        args = parse_args(raw_argv)
    return dispatch(args)


__all__ = ["main"]


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
