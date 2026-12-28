from __future__ import annotations

import pytest

pytest.importorskip("cryptography")

import stackemic
from stackemic.runtime.network.versions import (
    NodeVersions,
    installed_application_version,
    node_versions,
)


def test_a_name_without_an_entry_point_has_no_installed_version():
    assert installed_application_version("no-such-application-entry-point") is None


def test_node_versions_carry_the_stackemic_version():
    versions = node_versions("no-such-application-entry-point")
    assert versions == NodeVersions(stackemic=str(stackemic.__version__), application=None)
