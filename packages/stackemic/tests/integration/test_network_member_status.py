"""NetworkAPI.member_status checks a stored member certificate; holds_data and is_admin."""

from __future__ import annotations

import asyncio
import time

import pytest

pytest.importorskip("cryptography")

from stackemic.mesh import LocalNetwork, MemberStatus
from stackemic.runtime.boot.schema_startup import initialize_managed_schema_if_needed

from ._network_helpers import (
    certificate_for,
    make_app,
    make_network,
    new_network_seed,
    provision,
    revoke_directly,
    running,
)
from .network_support import make_admin


def build_pair(tmp_path):
    local = LocalNetwork()
    seed = new_network_seed()
    admin = make_app(
        tmp_path, "admin", network=make_network(local, roles=("admin",)), app_name="ms"
    )
    member = make_app(
        tmp_path, "member", network=make_network(local, roles=("client",)), app_name="ms"
    )
    make_admin(admin, seed)
    initialize_managed_schema_if_needed(admin)
    provision(member, seed, admin_id=admin.network.node_id)
    return admin, member, seed


def certificate(admin, member, seed, **options):
    return certificate_for(
        member.network.node_id,
        application=admin.network.application,
        network_seed=seed,
        **options,
    ).to_json()


async def test_a_valid_certificate_reports_its_node_permissions_and_tenant(tmp_path):
    admin, member, seed = build_pair(tmp_path)
    async with running(admin):
        status = admin.network.api.member_status(
            certificate(admin, member, seed, permissions=("client", "extra"), tenant="acme")
        )
        assert status == MemberStatus(member.network.node_id, ("client", "extra"), "acme", "valid")


async def test_a_revoked_node_is_reported_revoked(tmp_path):
    admin, member, seed = build_pair(tmp_path)
    async with running(admin):
        await asyncio.to_thread(revoke_directly, admin, member.network.node_id)
        await admin.network.revocations_changed()
        assert admin.network.api.member_status(certificate(admin, member, seed)).state == "revoked"


async def test_a_cut_off_makes_the_certificate_superseded(tmp_path):
    admin, member, seed = build_pair(tmp_path)
    async with running(admin):
        await asyncio.to_thread(
            revoke_directly, admin, member.network.node_id, issued_before=time.time() + 1
        )
        await admin.network.revocations_changed()
        assert (
            admin.network.api.member_status(certificate(admin, member, seed)).state == "superseded"
        )


async def test_an_old_certificate_is_expired(tmp_path):
    admin, member, seed = build_pair(tmp_path)
    async with running(admin):
        old = certificate(admin, member, seed, issued_at=time.time() - 7200, ttl=3600.0)
        status = admin.network.api.member_status(old)
        assert status.state == "expired"
        assert status.node_id == member.network.node_id


async def test_garbage_and_foreign_certificates_are_invalid(tmp_path):
    admin, member, seed = build_pair(tmp_path)
    async with running(admin):
        garbage = admin.network.api.member_status("not json")
        assert garbage == MemberStatus(None, (), None, "invalid")
        foreign = admin.network.api.member_status(
            certificate(admin, member, seed).replace(member.network.node_id, "0" * 64)
        )
        assert foreign.state == "invalid"
        other_network = certificate(admin, member, new_network_seed())
        assert admin.network.api.member_status(other_network).state == "invalid"


async def test_is_admin_and_holds_data(tmp_path):
    admin, member, _ = build_pair(tmp_path)
    async with running(admin):
        assert admin.network.api.is_admin is True
        assert member.network.api.is_admin is False
        assert admin.network.api.holds_data is True
        assert member.network.api.holds_data is False
