"""The access model: names, roles, requirements, and the one permission decision."""

from __future__ import annotations

from types import SimpleNamespace

import pytest
from stackemic.access import Access, AccessError, allows, validate_permission_name


def _model() -> Access:
    return Access(
        permissions=("items.read", "items.write", "data"),
        roles={"reader": ("items.read",), "editor": ("items.read", "items.write", "data")},
        requires={"items.write": ("data",)},
    )


@pytest.mark.parametrize("name", ["records:read", "terminal.view", "a-b_c", "admin"])
def test_names_follow_the_grammar(name):
    assert validate_permission_name(name, "label") == name


@pytest.mark.parametrize("name", ["Admin", "1x", "x..y", "a" * 65, "stackemic.x", "", 3])
def test_names_outside_the_grammar_are_refused(name):
    with pytest.raises(AccessError, match="label contains an invalid name"):
        validate_permission_name(name, "label")


def test_admin_is_always_in_the_vocabulary_and_cannot_be_declared():
    assert Access().vocabulary == {"admin"}
    assert Access().expand(("admin",)) == ("admin",)
    with pytest.raises(AccessError):
        Access(permissions=("admin",))
    with pytest.raises(AccessError):
        Access(permissions=("x",), roles={"admin": ("x",)})


def test_a_duplicate_permission_is_refused():
    with pytest.raises(AccessError):
        Access(permissions=("x", "x"))


def test_a_name_is_a_role_or_a_permission_never_both():
    with pytest.raises(AccessError):
        Access(permissions=("x", "y"), roles={"x": ("y",)})


def test_a_role_names_declared_permissions_only():
    with pytest.raises(AccessError, match="y"):
        Access(permissions=("x",), roles={"r": ("y",)})


def test_an_empty_role_is_refused():
    with pytest.raises(AccessError, match="must name at least one permission"):
        Access(permissions=("x",), roles={"r": ()})


def test_expand_gives_sorted_permissions_of_roles_and_permissions():
    assert _model().expand(("editor", "admin")) == ("admin", "data", "items.read", "items.write")
    assert _model().expand(("reader",)) == ("items.read",)


def test_expand_refuses_unknown_names_and_lists_known_names():
    with pytest.raises(AccessError, match="Known names: .*editor"):
        _model().expand(("nobody",))


@pytest.mark.parametrize("names", ["editor", ()])
def test_expand_refuses_a_string_and_an_empty_grant(names):
    with pytest.raises(AccessError):
        _model().expand(names)


def test_expand_refuses_a_grant_that_misses_a_requirement():
    with pytest.raises(AccessError, match="'items.write' needs data"):
        _model().expand(("items.write",))


def test_requires_names_declared_permissions_only():
    with pytest.raises(AccessError):
        Access(permissions=("x",), requires={"x": ("y",)})
    with pytest.raises(AccessError):
        Access(permissions=("x",), requires={"y": ("x",)})
    with pytest.raises(AccessError):
        Access(permissions=("x",), requires={"x": ("x",)})


def test_expand_known_ignores_unknown_names():
    assert _model().expand_known(("gone", "items.write")) == {"items.write"}


def test_resolve_keeps_the_declared_names_and_reports_the_others():
    grant = _model().resolve(("reader", "gone", "data", "also.gone"))
    assert grant.names == ("data", "reader")
    assert grant.permissions == ("data", "items.read")
    assert grant.undeclared == ("also.gone", "gone")
    assert grant.withheld == {}


def test_resolve_withholds_a_permission_whose_requirement_is_not_granted():
    grant = _model().resolve(("items.write", "items.read"))
    assert grant.permissions == ("items.read",)
    assert grant.withheld == {"items.write": ("data",)}


def test_resolve_withholds_every_permission_that_needs_a_withheld_one():
    chain = Access(permissions=("a", "b", "c", "d"), requires={"a": ("b",), "b": ("c",)})
    grant = chain.resolve(("a", "b", "d"))
    assert grant.permissions == ("d",)
    assert grant.withheld == {"a": ("b",), "b": ("c",)}


def test_resolve_of_a_grant_with_no_declared_name_gives_nothing():
    grant = _model().resolve(("gone",))
    assert (grant.names, grant.permissions, grant.undeclared) == ((), (), ("gone",))


def test_permissions_of_reads_granted_of_a_principal():
    assert _model().permissions_of(SimpleNamespace(granted=("reader",))) == {"items.read"}
    assert _model().permissions_of(SimpleNamespace(granted="reader")) == {"items.read"}
    assert _model().permissions_of(SimpleNamespace()) == set()


def test_merge_unions_permissions_and_requirements():
    other = Access(
        permissions=("data", "jobs", "items.write"),
        roles={"reader": ("data",)},
        requires={"items.write": ("jobs",)},
    )
    merged = Access(
        permissions=("data", "items.write"), requires={"items.write": ("data",)}
    ).merged_with(other, owner="child")
    assert merged.permissions == ("data", "items.write", "jobs")
    assert merged.requires["items.write"] == ("data", "jobs")
    assert merged.roles["reader"] == ("data",)


def test_merge_refuses_a_role_with_other_permissions():
    other = Access(permissions=("items.write",), roles={"reader": ("items.write",)})
    with pytest.raises(AccessError, match="'child' declares role 'reader'"):
        _model().merged_with(other, owner="child")


def test_allows_any_and_all():
    assert allows({"a"}, ["a", "b"], require_all=False)
    assert not allows({"a"}, ["a", "b"], require_all=True)
    assert not allows(set(), ["a"], require_all=False)
    assert allows(set(), [], require_all=False)
