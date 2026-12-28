"""Shared file locations synchronize between the nodes of a network."""

from __future__ import annotations

import asyncio
import logging

import pytest

pytest.importorskip("cryptography")

from stackemic import Files, tenant_scope
from stackemic.mesh import LocalNetwork

from ._network_helpers import (
    connections_settled,
    eventually,
    introduce,
    make_app,
    make_network,
    new_network_seed,
    provision,
    start_node,
    state_of,
    stop_node,
)


def build_nodes(
    tmp_path, names=("a", "b"), *, tenants=None, files_network=None, node_files_network=None
):
    local = LocalNetwork()
    seed = new_network_seed()
    apps = {
        name: make_app(
            tmp_path,
            name,
            network=make_network(local, scope="network", roles=("runner",)),
            app_name="files-app",
            files=Files(
                root=tmp_path / f"files-{name}",
                network=(node_files_network or {}).get(name, files_network or {}),
            ),
        )
        for name in names
    }
    for name, app in apps.items():
        provision(app, seed, tenant=(tenants or {}).get(name))
    first, *others = apps.values()
    for other in others:
        introduce(first, other)
    return apps


async def start_all(apps):
    for app in apps.values():
        await start_node(app)
    values = list(apps.values())
    for other in values[1:]:
        await eventually(
            lambda other=other: state_of(values[0], other.network.node_id) == "connected"
        )
    await connections_settled(*values)


async def stop_all(apps):
    for app in apps.values():
        await stop_node(app)


def has_bytes(app, location, path, content, *, tenant=None):
    try:
        target = app.files.path(location, path)
        if tenant is not None:
            with tenant_scope(tenant):
                target = app.files.path(location, path)
        return target.is_file() and target.read_bytes() == content
    except OSError:
        return False


async def test_a_write_on_one_node_appears_on_the_other_with_the_same_bytes(tmp_path):
    apps = build_nodes(tmp_path)
    try:
        await start_all(apps)
        await apps["a"].files.write("data", "reports/2026.json", b'{"a": 1}')
        await eventually(lambda: has_bytes(apps["b"], "data", "reports/2026.json", b'{"a": 1}'))
        # The network mode shares the roaming location too.
        await apps["b"].files.write("roaming", "prefs.txt", "dark")
        await eventually(lambda: has_bytes(apps["a"], "roaming", "prefs.txt", b"dark"))
    finally:
        await stop_all(apps)


async def test_an_overwrite_on_one_node_changes_the_file_on_the_other(tmp_path):
    apps = build_nodes(tmp_path)
    try:
        await start_all(apps)
        await apps["a"].files.write("data", "note.txt", b"first")
        await eventually(lambda: has_bytes(apps["b"], "data", "note.txt", b"first"))
        await apps["a"].files.write("data", "note.txt", b"second, longer")
        await eventually(lambda: has_bytes(apps["b"], "data", "note.txt", b"second, longer"))
    finally:
        await stop_all(apps)


async def test_a_delete_on_one_node_removes_the_file_on_the_other(tmp_path):
    apps = build_nodes(tmp_path)
    try:
        await start_all(apps)
        await apps["a"].files.write("data", "gone.txt", b"bytes")
        await eventually(lambda: has_bytes(apps["b"], "data", "gone.txt", b"bytes"))
        assert await apps["a"].files.delete("data", "gone.txt") is True
        await eventually(lambda: not apps["b"].files.path("data", "gone.txt").exists())
        # Writing the path again brings the file back.
        await apps["a"].files.write("data", "gone.txt", b"again")
        await eventually(lambda: has_bytes(apps["b"], "data", "gone.txt", b"again"))
    finally:
        await stop_all(apps)


async def test_a_file_present_before_the_network_starts_reaches_the_other_node(tmp_path):
    apps = build_nodes(tmp_path)
    try:
        target = apps["a"].files.path("data", "seed/existing.txt")
        target.parent.mkdir(parents=True)
        target.write_bytes(b"before the network")
        await start_all(apps)
        await eventually(
            lambda: has_bytes(apps["b"], "data", "seed/existing.txt", b"before the network")
        )
    finally:
        await stop_all(apps)


async def test_a_write_to_a_location_that_is_not_shared_never_reaches_the_other_node(tmp_path):
    apps = build_nodes(tmp_path)
    try:
        await start_all(apps)
        await apps["a"].files.write("cache", "private.txt", b"local only")
        await apps["a"].files.write("data", "marker.txt", b"shared")
        await eventually(lambda: has_bytes(apps["b"], "data", "marker.txt", b"shared"))
        await asyncio.sleep(0.5)
        assert not apps["b"].files.path("cache", "private.txt").exists()
    finally:
        await stop_all(apps)


async def test_a_local_folder_of_a_shared_location_never_reaches_the_other_node(tmp_path):
    apps = build_nodes(tmp_path, files_network={"data/cache": "local"})
    try:
        await start_all(apps)
        await apps["a"].files.write("data", "cache/private.txt", b"local only")
        await apps["a"].files.write("data", "marker.txt", b"shared")
        await eventually(lambda: has_bytes(apps["b"], "data", "marker.txt", b"shared"))
        await asyncio.sleep(0.5)
        assert not apps["b"].files.path("data", "cache/private.txt").exists()
    finally:
        await stop_all(apps)


async def test_a_node_warns_once_per_location_for_the_remote_files_it_keeps_local(tmp_path, caplog):
    # Node a shares all of data; node b keeps data/cache local. The files of that folder never
    # reach b, and b warns once for the location, not once per file.
    apps = build_nodes(tmp_path, node_files_network={"b": {"data/cache": "local"}})
    try:
        await start_all(apps)
        with caplog.at_level(logging.WARNING, logger="stackemic.network"):
            for index in range(3):
                await apps["a"].files.write("data", f"cache/{index}.txt", b"cached")
            await apps["a"].files.write("data", "marker.txt", b"shared")
            await eventually(lambda: has_bytes(apps["b"], "data", "marker.txt", b"shared"))
            await asyncio.sleep(0.5)
        for index in range(3):
            assert not apps["b"].files.path("data", f"cache/{index}.txt").exists()
        skipped = [
            record for record in caplog.records if "local on this node" in record.getMessage()
        ]
        assert len(skipped) == 1
        assert len(apps["b"].network.files_sync._warned) == 1
    finally:
        await stop_all(apps)


async def test_a_tenant_write_reaches_the_node_of_that_tenant_only(tmp_path):
    apps = build_nodes(tmp_path, ("a", "b", "c"), tenants={"b": "t1", "c": "t2"})
    try:
        await start_all(apps)
        with tenant_scope("t1"):
            await apps["a"].files.write("data", "tenant.txt", b"for t1")
        await eventually(lambda: has_bytes(apps["b"], "data", "tenant.txt", b"for t1", tenant="t1"))
        await asyncio.sleep(0.5)
        for tenant in ("t1", "t2", None):
            if tenant is None:
                located = apps["c"].files.path("data", "tenant.txt")
            else:
                with tenant_scope(tenant):
                    located = apps["c"].files.path("data", "tenant.txt")
            assert not located.exists()
    finally:
        await stop_all(apps)
