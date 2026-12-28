import pytest
from stackemic.mesh import NetworkConfigError
from stackemic.mesh.scope import resolve, validate_data_scope, validate_mode


def _resolve(**overrides):
    values = dict(kind="table", declared=None, override=None, mode="local", networked=True)
    values.update(overrides)
    return resolve(**values)


def test_without_a_network_everything_is_local():
    assert _resolve(networked=False, declared="owner", override="multi_writer") == (
        "local",
        "no_network",
    )


def test_override_beats_declared_and_declared_beats_mode():
    assert _resolve(declared="owner", override="local", mode="network") == ("local", "override")
    assert _resolve(declared="owner", mode="network") == ("owner", "declared")


def test_mode_defaults():
    assert _resolve(mode="local") == ("local", "mode")
    assert _resolve(kind="job", mode="network") == ("default", "mode")
    for kind in ("table", "vector_index", "plugin_table", "file"):
        assert _resolve(kind=kind, mode="network") == ("multi_writer", "mode")


def test_validate_data_scope_refuses_owner_when_not_allowed():
    assert validate_data_scope("owner", what="x", allow_owner=True) == "owner"
    with pytest.raises(NetworkConfigError):
        validate_data_scope("owner", what="x", allow_owner=False)
    with pytest.raises(NetworkConfigError):
        validate_data_scope("shared", what="x", allow_owner=True)


def test_validate_mode_refuses_unknown_values():
    assert validate_mode("network") == "network"
    with pytest.raises(NetworkConfigError):
        validate_mode("shared")


def test_network_task_defaults_follow_the_mode():
    assert _resolve(kind="network_task", mode="local") == ("local", "mode")
    assert _resolve(kind="network_task", mode="network") == ("network", "mode")
    assert _resolve(kind="network_task", mode="network", networked=False) == ("local", "no_network")


def test_network_task_override_beats_declaration_and_declaration_beats_mode():
    assert _resolve(kind="network_task", declared="network", override="local", mode="network") == (
        "local",
        "override",
    )
    assert _resolve(kind="network_task", declared="local", mode="network") == ("local", "declared")
    assert _resolve(kind="network_task", declared="network", mode="local") == (
        "network",
        "declared",
    )


def test_validate_network_task_scope_accepts_local_and_network_only():
    from stackemic.mesh.scope import validate_network_task_scope

    assert validate_network_task_scope("local") == "local"
    assert validate_network_task_scope("network") == "network"
    for bad in ("owner", "multi_writer", "default", None, 3):
        with pytest.raises(NetworkConfigError, match="network task scope"):
            validate_network_task_scope(bad)
