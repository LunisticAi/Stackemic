"""The node network configuration lives in stackemic.mesh."""

from __future__ import annotations

import importlib.util

import stackemic
from stackemic.mesh import Network, NodeView, Service


def test_root_exports_come_from_stackemic_mesh() -> None:
    assert stackemic.Network is Network
    assert stackemic.NodeView is NodeView
    assert stackemic.Service is Service


def test_there_is_no_stackemic_network_module() -> None:
    assert importlib.util.find_spec("stackemic.network") is None
