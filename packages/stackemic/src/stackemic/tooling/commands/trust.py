"""Manage the workspaces Stackemic tools may import or run."""

from __future__ import annotations

from argparse import Namespace
from pathlib import Path

from stackemic.tooling import trust as trust_store


def handle_trust(args: Namespace) -> int:
    if args.trust_cmd == "list":
        for path in trust_store.trusted_paths():
            print(path)
        return 0
    path = Path(args.path)
    if args.trust_cmd == "add":
        trust_store.trust(path)
        print(f"Trusted {path.expanduser().resolve()}")
        return 0
    trust_store.untrust(path)
    print(f"Untrusted {path.expanduser().resolve()}")
    return 0
