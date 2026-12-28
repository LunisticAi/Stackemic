from __future__ import annotations

import tomllib
from dataclasses import FrozenInstanceError
from pathlib import Path

import pytest
from stackemic.adapters.iroh import Iroh
from stackemic.mesh import NetworkConfigError, is_peer_transport_provider
from stackemic.packaging.distributions import OFFICIAL_DISTRIBUTIONS


def test_profile_and_import_path() -> None:
    manifest = tomllib.loads((Path(__file__).parents[1] / "pyproject.toml").read_text())
    extension = manifest["tool"]["stackemic"]["extension"]
    assert (extension["id"], extension["profile"]) == ("iroh", "peer-transport")
    assert manifest["project"]["name"] == "stackemic-iroh"
    assert Iroh.__module__ == "stackemic.adapters.iroh.transport"


def test_official_distribution_listing() -> None:
    names = {distribution.name: distribution for distribution in OFFICIAL_DISTRIBUTIONS}
    assert names["stackemic-iroh"].required is False


def test_iroh_is_a_peer_transport_provider() -> None:
    transport = Iroh(relays=("https://relay.example.com",))
    assert is_peer_transport_provider(transport) and transport.name == "iroh"
    with pytest.raises(FrozenInstanceError):
        transport.name = "other"  # type: ignore[misc]


@pytest.mark.parametrize(
    "kwargs",
    [{}, {"relays": ("http://relay.example.com",)}, {"relays": ("relay.example.com",)}],
)
def test_invalid_relay_configuration(kwargs) -> None:
    with pytest.raises(NetworkConfigError):
        Iroh(**kwargs)


def test_local_testing_needs_a_bind_address_instead_of_relays() -> None:
    assert Iroh(relays=(), bind_address="127.0.0.1:0").relays == ()


def test_offline_invite_address_uses_the_first_relay() -> None:
    node = "a" * 64
    address = Iroh(relays=("https://one.example.com", "https://two.example.com")).address_for(node)
    assert (address.node_id, address.relay_url, address.direct_addresses) == (
        node,
        "https://one.example.com",
        (),
    )
