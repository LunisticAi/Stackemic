"""Stackemic(access=...): the application model, merged applications, and boot checks."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from stackemic import GET, BaseModel, Stack, Stackemic, network
from stackemic.access import Access, AccessError
from stackemic.databases import SQLite


class AccessThing(BaseModel):
    __tablename__ = "access_things"

    title: str = ""


class AccessRoot(BaseModel):
    __tablename__ = "access_roots"

    title: str = ""


def _app(tmp_path: Path, name: str, stacks: list[Any], **options: Any) -> Stackemic:
    return Stackemic(
        name,
        stacks=stacks,
        database=SQLite(str(tmp_path / f"{name}.db")),
        mode="dev",
        schema_management={"mode": "bootstrap"},
        project_root=tmp_path / name,
        **options,
    )


def _child(tmp_path: Path, access: Access) -> Stackemic:
    return _app(tmp_path, "child", [Stack(AccessThing)], access=access)


def test_an_application_without_access_has_the_admin_vocabulary_only(tmp_path):
    app = _app(tmp_path, "plain", [Stack(AccessThing)])
    assert app.access.vocabulary == {"admin"}


def test_access_must_be_an_access_instance(tmp_path):
    with pytest.raises(TypeError, match="requires an Access"):
        _app(tmp_path, "wrong", [Stack(AccessThing)], access={"permissions": ()})


def test_a_merged_application_adds_its_permissions_and_roles(tmp_path):
    child = _child(tmp_path, Access(permissions=("kid",), roles={"minor": ("kid",)}))
    root = _app(
        tmp_path,
        "root",
        [Stack(AccessRoot)],
        access=Access(permissions=("top",)),
        apps=[child],
        apps_modes={"child": "merge"},
    )
    assert root.access.vocabulary == {"admin", "top", "kid"}
    assert root.access.expand(("minor",)) == ("kid",)


def test_a_merged_role_with_other_permissions_fails_at_construction(tmp_path):
    child = _child(tmp_path, Access(permissions=("kid",), roles={"r": ("kid",)}))
    with pytest.raises(AccessError, match="declares role 'r'"):
        _app(
            tmp_path,
            "root",
            [Stack(AccessRoot)],
            access=Access(permissions=("top",), roles={"r": ("top",)}),
            apps=[child],
            apps_modes={"child": "merge"},
        )


def test_a_preserved_application_keeps_its_own_access(tmp_path):
    child = _child(tmp_path, Access(permissions=("kid",)))
    root = _app(
        tmp_path,
        "root",
        [Stack(AccessRoot)],
        apps=[child],
        apps_modes={"child": "preserve"},
    )
    assert root.access.vocabulary == {"admin"}
    assert child.access.vocabulary == {"admin", "kid"}


def _guarded(permission: str) -> type[BaseModel]:
    class Guarded(BaseModel):
        __tablename__ = f"guarded_{permission.replace('.', '_')}"

        title: str = ""

        @GET("secret", permissions=[permission])
        def secret(self):
            return {}

    return Guarded


def test_a_route_with_an_undeclared_permission_fails_at_construction(tmp_path):
    with pytest.raises(AccessError, match="'items.read'.*Declared permissions: admin"):
        _app(tmp_path, "undeclared", [Stack(_guarded("items.read"))])


def test_a_route_with_a_declared_permission_boots(tmp_path):
    _app(
        tmp_path,
        "declared",
        [Stack(_guarded("items.write"))],
        access=Access(permissions=("items.write",)),
    )


def test_admin_is_always_a_valid_route_permission(tmp_path):
    _app(tmp_path, "admins", [Stack(_guarded("admin"))])


def test_a_network_task_with_an_undeclared_permission_fails_at_construction(tmp_path):
    class Watched(BaseModel):
        __tablename__ = "watched_things"

        title: str = ""

        @network(permission="builds")
        async def watch(self):
            return None

    with pytest.raises(AccessError, match="needs permission 'builds'"):
        _app(tmp_path, "tasks", [Stack(Watched)])
