"""The request contract between the toolbox installer and an installed tool's probe.

The installer runs ``python -I -m stackemic.tooling.toolbox.probe`` inside the
installed tool with no arguments and writes one JSON object to its stdin. The
probe module comes from the Stackemic version installed in that tool, so both
sides must agree on ``PROBE_PROTOCOL``. Change it whenever a field is added,
removed, or changes meaning.
"""

from __future__ import annotations

PROBE_PROTOCOL = 1
"""The request version this Stackemic installer sends and this probe accepts."""

PROBE_FIELDS = frozenset(
    {
        "application",
        "interface",
        "surface",
        "export_names",
        "executable",
        "distribution_name",
        "version",
        "script_target",
        "payload_hashes",
        "scripts",
        "requirements",
        "extras",
    }
)
"""The request fields besides ``protocol``; each is one ``probe()`` argument."""

PROBE_ERROR_PREFIX = "STACKEMIC_TOOLBOX_PROBE_ERROR:"
"""The stderr prefix of a controlled, credential-free probe failure reason."""

PROBE_PROTOCOL_EXIT = 2
"""The only exit code a probe uses to reject a request it cannot read."""

PROBE_PROTOCOL_DIFFERS = "probe protocol differs"
"""The reason reported for a probe that rejects the installer's request."""
