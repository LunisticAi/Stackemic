"""`stackemic network` — initialise, invite, join, leave, list, revoke, grant member roles, set admin
roles, inspect, manage the quarantine, and release leases."""

from __future__ import annotations

import asyncio
import json
import sys
from argparse import Namespace
from dataclasses import asdict
from typing import Any

from sqlalchemy import select

from stackemic.mesh import (
    Certificate,
    InviteTicket,
    MembershipError,
    NetworkConfigError,
    NetworkError,
)
from stackemic.mesh.identity import (
    CERTIFICATE_FILE,
    NETWORK_PUBLIC_FILE,
    create_node_key,
    import_node_key,
    read_node_id,
    read_private_text,
)
from stackemic.mesh.leases import validate_lease_name
from stackemic.mesh.schema import NETWORK_GRANTS_TABLE, NETWORK_NODES_TABLE
from stackemic.runtime.application_service import (
    ApplicationRuntimeClient,
    ApplicationRuntimeError,
)
from stackemic.runtime.boot.schema_startup import initialize_managed_schema_if_needed
from stackemic.runtime.leases.authority import LeaseAuthority, TableLeaseStore
from stackemic.runtime.leases.clock import boot_clock
from stackemic.runtime.network import membership
from stackemic.runtime.network.api import QuarantineAPI
from stackemic.runtime.network.versions import release_relation

from .run_loader import load_stackemic_instance


def _names(value: str | None) -> list[str]:
    return [name.strip() for name in (value or "").split(",") if name.strip()]


def _emit(payload: Any) -> None:
    print(json.dumps(payload, allow_nan=False, indent=2, sort_keys=True))


def _fail(code: str, message: str) -> int:
    print(json.dumps({"error": {"code": code, "message": message}}), file=sys.stderr)
    return 2


def _quarantine(runtime: Any, args: Namespace) -> int:
    api = QuarantineAPI(runtime)
    selection = {
        "origin": args.origin,
        "table": args.table,
        "reason": args.reason,
        "fingerprint": args.fingerprint,
    }
    if args.action == "list":
        if args.limit < 1:
            return _fail("quarantine_limit_invalid", "--limit must be positive.")
        _emit([asdict(item) for item in api.list(**selection, limit=args.limit)])
        return 0
    if all(value is None for value in selection.values()) and not args.everything:
        return _fail(
            "quarantine_selection_required",
            "Name --origin, --table, --reason, or --fingerprint, or pass --all.",
        )
    _emit({"discarded": api.discard(**selection, everything=args.everything)})
    return 0


def _hydrate(runtime: Any) -> None:
    """Load the stored membership without verifying it, so offline commands can use it."""

    try:
        runtime.network_id = read_private_text(runtime.key_dir / NETWORK_PUBLIC_FILE).strip()
        runtime.certificate = Certificate.from_json(
            read_private_text(runtime.key_dir / CERTIFICATE_FILE)
        )
    except NetworkError:
        runtime.network_id = None
        runtime.certificate = None


def _members(runtime: Any) -> list[dict[str, Any]]:
    revoked, _ = runtime.revocations()
    own_version = runtime.versions.application
    plan = runtime.replication_plan
    own_digest = plan.digest if plan is not None else None
    with runtime.session() as session:
        grants = (
            {
                row["node_id"]: dict(row)
                for row in session.execute(select(NETWORK_GRANTS_TABLE)).mappings()
            }
            if membership.is_admin(runtime)
            else {}
        )
        rows = session.execute(
            select(NETWORK_NODES_TABLE).order_by(NETWORK_NODES_TABLE.c.node_id)
        ).mappings()
        members = [
            {
                "node_id": row["node_id"],
                "application": row["application"],
                "permissions": json.loads(row["permissions"] or "[]"),
                "address": json.loads(row["address"]),
                "last_seen_at": row["last_seen_at"],
                "path": row["path"],
                "rtt_ms": row["rtt_ms"],
                "protocols": json.loads(row["protocols"] or "[]"),
                "stackemic_version": row["stackemic_version"],
                "application_version": row["application_version"],
                "replication_digest": row["replication_digest"],
                "release": None
                if row["node_id"] == runtime.node_id
                else release_relation(
                    own_version,
                    own_digest,
                    row["application_version"],
                    row["replication_digest"],
                ),
                "revoked": row["node_id"] in revoked,
                "self": row["node_id"] == runtime.node_id,
            }
            for row in rows
        ]
    for member in members:
        grant = grants.get(member["node_id"])
        if grant is not None:
            member.update(_grant_view(runtime, grant, member["permissions"]))
    return members


def _grant_view(runtime: Any, grant: dict[str, Any], permissions: list[str]) -> dict[str, Any]:
    """What the admin granted, and whether the certificate of the node does not hold it yet."""

    granted = json.loads(grant["roles"])
    resolved = membership.resolve_grant(runtime, grant["application"], granted)
    return {
        "granted": granted,
        "undeclared": list(resolved.undeclared),
        "withheld": {name: list(missing) for name, missing in resolved.withheld.items()},
        "pending": list(resolved.permissions) != sorted(permissions),
    }


def _handle_key(args: Namespace) -> int:
    command = args.network_key_cmd
    if command == "create":
        node_id = create_node_key(args.key_dir)
    elif command == "import":
        node_id = import_node_key(args.key_dir, args.source)
    else:
        node_id = read_node_id(args.key_dir)
    _emit({"node": node_id})
    return 0


def _notify_running_node(instance: Any) -> bool:
    """Tell the runtime service of this application about a revocation; False when none runs."""

    try:
        return ApplicationRuntimeClient.for_observation(
            app_name=str(instance.name)
        ).notify_network_revocation()
    except (ApplicationRuntimeError, ValueError):
        return False


def handle_network(args: Namespace) -> int:
    try:
        if args.network_cmd == "key":
            return _handle_key(args)
        instance = load_stackemic_instance(args.app)
        runtime = getattr(instance, "network", None)
        if runtime is None:
            raise NetworkConfigError(
                "Node network is disabled. Pass network=Network(...) to Stackemic."
            )
        initialize_managed_schema_if_needed(instance)
        _hydrate(runtime)
        command = args.network_cmd
        if command == "init":
            _emit(membership.init_network(instance))
        elif command == "invite":
            ticket = membership.create_invite(
                instance,
                roles=_names(args.roles),
                tenant=args.tenant,
                ttl_seconds=args.ttl,
                application=args.application,
                labels=tuple(args.label or ()),
            )
            print(ticket.encode())
        elif command == "join":
            certificate = asyncio.run(membership.join(instance, InviteTicket.decode(args.ticket)))
            _emit(
                {
                    "network": certificate.network,
                    "node": certificate.node,
                    "permissions": list(certificate.permissions),
                    "expires_at": certificate.expires_at,
                }
            )
        elif command == "leave":
            _emit(asyncio.run(membership.leave(instance, discard_data=args.discard_data)))
        elif command == "members":
            _emit(_members(runtime))
        elif command == "revoke":
            result = membership.revoke(instance, args.node_id, args.reason, force=args.force)
            _emit({**result, "running_node_notified": _notify_running_node(instance)})
        elif command == "grant":
            result = membership.grant_roles(
                instance,
                args.node_id,
                None if args.roles is None else _names(args.roles),
                add=_names(args.add),
                remove=_names(args.remove),
            )
            notified = _notify_running_node(instance) if result["changed"] else False
            _emit({**result, "running_node_notified": notified})
        elif command == "roles":
            _emit(membership.set_roles(instance))
        elif command == "status":
            # The same check as a served start: a membership that cannot be used is reported with
            # its reason, never as a missing one.
            reason = runtime.membership_problem() if runtime.holds_membership() else None
            certificate = runtime.certificate
            configured = sorted(runtime.configured_permissions)
            if reason is not None:
                state = "membership_invalid"
            else:
                state = "not_joined" if certificate is None else "joined"
            status = {
                "node": runtime.node_id,
                "state": state,
                "reason": reason,
                "network": runtime.network_id,
                # A joined node has the permissions of its certificate.
                "permissions": configured if certificate is None else list(certificate.permissions),
                "certificate_expires_at": None if certificate is None else certificate.expires_at,
                "membership": (None if certificate is None else asdict(runtime.membership_state())),
                "nodes": _members(runtime),
                "quarantine": [
                    {**asdict(item), "waiting": item.waiting}
                    for item in QuarantineAPI(runtime).summary()
                ],
            }
            if status["permissions"] != configured:
                status["configured_permissions"] = configured
            _emit(status)
        elif command == "quarantine":
            return _quarantine(runtime, args)
        elif command == "leases":
            _emit([asdict(view) for view in instance.leases.list(args.prefix, network="network")])
        elif command == "release-lease":
            if not membership.is_admin(runtime):
                raise MembershipError("Only the network admin can release a lease.")
            name = validate_lease_name(args.name)
            authority = LeaseAuthority(
                TableLeaseStore(runtime),
                clock=boot_clock,
                grace_seconds=runtime.config.lease_grace_seconds,
            )
            record = authority.force_release(runtime.application, name)
            if record is None:
                return _fail("lease_not_found", f"No lease is named {name!r}.")
            _emit(asdict(record))
        else:  # pragma: no cover - argparse enforces the choices
            return _fail("network_command_unknown", f"Unknown network command: {command}")
        return 0
    except NetworkError as error:
        return _fail(error.code, str(error))
    except Exception as error:  # surface any other failure as the same JSON error shape
        return _fail("network_command_failed", str(error))


__all__ = ["handle_network"]
