"""The push application merges into a network root."""

from __future__ import annotations

import pytest

pytest.importorskip("cryptography")

from stackemic import BaseModel, JobsConfig, SchemaManagementConfig, Stack, Stackemic
from stackemic.access import Access
from stackemic.databases import SQLite
from stackemic.mesh import LocalNetwork, LocalTransport, Network
from stackemic.plugins.push import push_application
from stackemic.runtime.network.replication import build_replication_plan

BOOTSTRAP = SchemaManagementConfig(mode="bootstrap")


class Gate(Stack(BaseModel)):
    pass


def make_root(tmp_path):
    return Stackemic(
        "root",
        stacks=[Gate],
        apps=[
            push_application(
                SQLite(str(tmp_path / "push.db")),
                mode="dev",
                project_root=tmp_path,
                schema_management=BOOTSTRAP,
            )
        ],
        apps_modes={"push": "merge"},
        database=SQLite(str(tmp_path / "root.db")),
        jobs=JobsConfig(),
        access=Access(permissions=("client",)),
        network=Network(
            transport=LocalTransport(LocalNetwork()),
            roles=("admin",),
            data_permissions=("admin", "client"),
        ),
        project_root=tmp_path,
        mode="dev",
        schema_management=BOOTSTRAP,
        policy_defaults={"auth": {"enabled": False, "required": False}},
    )


def test_the_push_application_merges_into_a_network_root(tmp_path) -> None:
    root = make_root(tmp_path)
    plan = build_replication_plan(root)
    registrations = plan.tables["stackemic_push_registrations"]
    settings = plan.tables["stackemic_push_settings"]
    assert registrations.policy == "multi_writer" and not registrations.admin_written
    assert settings.policy == "multi_writer" and settings.admin_written
    assert "stackemic_push_sends" not in plan.tables
