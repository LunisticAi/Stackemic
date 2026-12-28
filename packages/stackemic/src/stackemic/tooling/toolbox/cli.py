"""Project-environment adapter command dispatcher."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from .install import InstallContext
from .registry import discover_command_groups, dispatch_command, mount_command_groups


def main(argv: list[str] | None = None) -> int:
    try:
        values = sys.argv[1:] if argv is None else argv
        if values[:1] == ["core"]:
            from . import management

            if len(values) < 3:
                raise ValueError("Core tool requires an operation and project.")
            operation, project = values[1:3]
            if operation == "plan" and len(values) == 3:
                return management.project_plan(Path(project))
            if operation == "install" and len(values) == 3:
                return management.project_install(Path(project))
            if operation == "upgrade" and len(values) == 4:
                return management.project_upgrade(Path(project), values[3])
            raise ValueError("Unknown core tool operation.")
        parser = argparse.ArgumentParser(prog="stackemic tool")
        mount_command_groups(parser, discover_command_groups())
        args = parser.parse_args(values)
        return int(dispatch_command(args, context=InstallContext()))
    except (TypeError, ValueError, LookupError, ImportError, RuntimeError, OSError) as exc:
        print(f"Toolbox error: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
