"""Checks of the names that callers give to Git."""

from __future__ import annotations

from .errors import GitArgumentError


def _has_control_character(value: str) -> bool:
    return any(ord(character) < 32 or ord(character) == 127 for character in value)


def check_revision(revision: str) -> str:
    """Return ``revision``, or raise when Git could read it as an option or as more than one."""
    if not isinstance(revision, str) or not revision:
        raise GitArgumentError("The revision is empty")
    if revision.startswith("-") or _has_control_character(revision) or ".." in revision:
        raise GitArgumentError(f"The revision is not valid: {revision!r}")
    return revision


def check_branch(name: str) -> str:
    """Return ``name``, or raise when Git refuses it as a branch name."""
    parts = name.split("/") if isinstance(name, str) else [""]
    refused = (
        any(not part or part.startswith(".") or part.endswith((".lock", ".")) for part in parts)
        or name.startswith("-")
        or name in ("@", "HEAD")
        or any(text in name for text in ("..", "@{", *"~^:?*[\\ "))
        or _has_control_character(name)
    )
    if refused:
        raise GitArgumentError(f"The branch name is not valid: {name!r}")
    return name


def check_remote(remote: str) -> str:
    """Return ``remote``, a name or an address, or raise when Git could read it as an option."""
    if not isinstance(remote, str) or not remote:
        raise GitArgumentError("The remote is empty")
    if remote.startswith("-") or _has_control_character(remote):
        raise GitArgumentError(f"The remote is not valid: {remote!r}")
    return remote


def check_refspec(refspec: str) -> str:
    """Return ``refspec``, or raise when Git could read it as an option or as more than one."""
    if not isinstance(refspec, str) or not refspec:
        raise GitArgumentError("The ref is empty")
    if refspec.startswith("-") or " " in refspec or _has_control_character(refspec):
        raise GitArgumentError(f"The ref is not valid: {refspec!r}")
    return refspec


__all__ = ["check_branch", "check_refspec", "check_remote", "check_revision"]
