"""Colors of the styled setup interface.

The brand colors come from the LunisticAi design system. Its dispatch (target ``stackemic``,
output ``setup-terminal``) writes ``brand/``; do not edit that folder. ``DARK`` is for dark
terminal backgrounds and ``LIGHT`` for light ones, each checked for contrast on both.

``STACKEMIC_THEME`` selects ``dark``, ``light``, or ``plain`` (basic terminal colors).
Without it, a light background in ``COLORFGBG`` selects ``light``; else ``dark``.
``NO_COLOR`` turns every color off, as rich and prompt_toolkit read it themselves.
"""

from __future__ import annotations

import os
from collections.abc import Mapping

from . import brand

THEME_ENV = "STACKEMIC_THEME"
MODES = ("dark", "light", "plain")

PLAIN: Mapping[str, str] = {
    "text": "default",
    "muted": "dim",
    "border": "default",
    "accent": "cyan",
    "secondary": "cyan",
    "action": "cyan",
    "success": "green",
    "warning": "yellow",
    "info": "cyan",
    "danger": "red",
}

# Style name in the interface markup -> (palette role, text attributes).
STYLES: Mapping[str, tuple[str, tuple[str, ...]]] = {
    "setup.title": ("text", ("bold",)),
    "setup.release": ("accent", ("bold",)),
    "setup.frame": ("accent", ()),
    "setup.border": ("border", ()),
    "setup.heading": ("secondary", ("bold",)),
    "setup.muted": ("muted", ()),
    "setup.hint": ("warning", ()),
    "setup.spinner": ("accent", ()),
    "setup.status.ok": ("success", ()),
    "setup.status.warn": ("warning", ()),
    "setup.action.install": ("info", ()),
    "setup.action.upgrade": ("info", ()),
    "setup.action.restore": ("info", ()),
    "setup.action.keep": ("success", ()),
    "setup.action.skip": ("muted", ()),
    "setup.action.remove": ("danger", ()),
    "setup.action.blocked": ("danger", ("bold",)),
    "setup.outcome.done": ("success", ()),
    "setup.outcome.kept": ("success", ()),
    "setup.outcome.skipped": ("muted", ()),
    "setup.outcome.blocked": ("danger", ()),
    "setup.outcome.failed": ("danger", ("bold",)),
}

# ANSI background colors 7 and 9 to 15 are light; 0 to 6 and 8 are dark.
_LIGHT_BACKGROUNDS = frozenset({7, *range(9, 16)})


def _colorfgbg_mode(value: str) -> str | None:
    background = value.rsplit(";", 1)[-1].strip()
    if not background.isdigit():
        return None
    return "light" if int(background) in _LIGHT_BACKGROUNDS else "dark"


def terminal_mode(environ: Mapping[str, str] | None = None) -> str:
    """Return ``dark``, ``light``, or ``plain`` for the current terminal."""
    variables = os.environ if environ is None else environ
    choice = variables.get(THEME_ENV, "").strip().lower()
    if choice in MODES:
        return choice
    return _colorfgbg_mode(variables.get("COLORFGBG", "")) or "dark"


def palette(mode: str) -> Mapping[str, str]:
    return {"dark": brand.DARK, "light": brand.LIGHT}.get(mode, PLAIN)


def rich_styles(mode: str) -> dict[str, str]:
    """Every interface style as a rich style string."""
    colors = palette(mode)
    return {
        name: " ".join([*attributes, colors[role]]) for name, (role, attributes) in STYLES.items()
    }


# prompt_toolkit draws ``selected`` in reverse video by default. A selected item must show
# only its checkbox, ``[x]``, so every mode turns reverse video off.
_NOT_REVERSED = "noreverse"


def prompt_styles(mode: str) -> list[tuple[str, str]]:
    """questionary style rules; plain mode keeps the questionary colors."""
    if mode not in ("dark", "light"):
        return [("selected", f"{_NOT_REVERSED} bold")]
    colors = palette(mode)
    return [
        ("qmark", f"fg:{colors['accent']} bold"),
        ("question", "bold"),
        ("answer", f"fg:{colors['secondary']} bold"),
        ("pointer", f"fg:{colors['action']} bold"),
        ("highlighted", f"fg:{colors['action']} bold"),
        # Only the [x] of a selected item: titles are styled parts (see ``ui_rich``).
        ("selected", f"{_NOT_REVERSED} fg:{colors['success']} bold"),
        ("status-ok", f"fg:{colors['success']}"),
        ("status-warn", f"fg:{colors['warning']}"),
        ("note", f"fg:{colors['muted']}"),
        ("instruction", f"fg:{colors['muted']}"),
        ("separator", f"fg:{colors['border']}"),
        ("disabled", f"fg:{colors['muted']} italic"),
    ]


__all__ = [
    "MODES",
    "PLAIN",
    "STYLES",
    "THEME_ENV",
    "palette",
    "prompt_styles",
    "rich_styles",
    "terminal_mode",
]
