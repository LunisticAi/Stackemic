from __future__ import annotations

import importlib
import json
import sys
import textwrap
import uuid
from pathlib import Path

import pytest

pytest.importorskip("cryptography")

import stackemic
from sqlalchemy import create_engine, text
from stackemic.databases.migrations import migration_connection, prepare_database
from stackemic.mesh.protocol import PEER_PROTOCOLS
from stackemic.mesh.schema import (
    NETWORK_GRANTS_TABLE,
    NETWORK_INVITES_TABLE,
    NETWORK_NODES_TABLE,
)
from stackemic.runtime.application_service import ApplicationRuntimeClient
from stackemic.runtime.services.schema_management.target import migration_target
from stackemic.security.files import write_private_text
from stackemic.tooling.cli import main
from stackemic.tooling.parser import build_parser

MODELS = """
    from stackemic import BaseModel

    class Note(BaseModel):
        __tablename__ = "{table}"
        title: str
"""

MODULE = """
    import os
    from {models} import Note
    from stackemic import SchemaManagementConfig, Stack, Stackemic
    from stackemic.access import Access
    from stackemic.databases import SQLite
    from stackemic.mesh import LocalNetwork, LocalTransport, Network

    app = Stackemic(
        "cli-network",
        stacks=[Stack(Note)],
        database=SQLite(os.environ["NETCLI_DB"]),
        network=Network(transport=LocalTransport(LocalNetwork()), roles={roles}),
        mode="dev",
        schema_management=SchemaManagementConfig(mode="bootstrap"),
        project_root=os.environ["NETCLI_ROOT"],
        access=Access(permissions=("client", "runner")),
    ) if {enabled} else Stackemic(
        "cli-network",
        stacks=[Stack(Note)],
        database=SQLite(os.environ["NETCLI_DB"]),
        mode="dev",
        schema_management=SchemaManagementConfig(mode="bootstrap"),
        project_root=os.environ["NETCLI_ROOT"],
        access=Access(permissions=("client", "runner")),
    )
"""


@pytest.fixture
def make_app(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    # One model per test: the loads of a test share its database, and a second class on the
    # same table would warn.
    suffix = uuid.uuid4().hex
    models = f"netcli_models_{suffix}"
    (tmp_path / f"{models}.py").write_text(
        textwrap.dedent(MODELS).format(table=f"cli_notes_{suffix}")
    )
    created: list[str] = [models]

    def factory(
        *, roles: tuple[str, ...] = ("admin",), enabled: bool = True, name: str = "node"
    ) -> str:
        module = f"netcli_{uuid.uuid4().hex}"
        project_root = tmp_path / module
        project_root.mkdir()
        (tmp_path / f"{module}.py").write_text(
            textwrap.dedent(MODULE).format(models=models, roles=roles, enabled=enabled)
        )
        monkeypatch.syspath_prepend(str(tmp_path))
        monkeypatch.setenv("NETCLI_DB", str(tmp_path / f"{name}.db"))
        monkeypatch.setenv("NETCLI_ROOT", str(project_root))
        created.append(module)
        app = importlib.import_module(module).app
        with migration_connection(app.database_runtime.engine) as connection:
            prepare_database(migration_target(app), connection, app=app)
        return f"{module}:app"

    yield factory
    for module in created:
        sys.modules.pop(module, None)


@pytest.fixture(autouse=True)
def no_running_node(monkeypatch: pytest.MonkeyPatch) -> list[int]:
    """No runtime service runs; ``notified`` counts the notices that a command sends."""

    notified: list[int] = []

    def notify(self) -> bool:
        notified.append(1)
        return False

    monkeypatch.setattr(ApplicationRuntimeClient, "notify_network_revocation", notify)
    return notified


def run(capsys, *argv: str) -> tuple[int, str, str]:
    code = main(["network", *argv])
    captured = capsys.readouterr()
    return code, captured.out, captured.err


def test_grant_command_parses_node_and_roles():
    args = build_parser().parse_args(["network", "grant", "--app", "m:a", "b" * 64, "--roles", "x"])
    assert (args.network_cmd, args.node_id, args.roles) == ("grant", "b" * 64, "x")


def test_grant_command_parses_added_and_removed_names():
    args = build_parser().parse_args(
        ["network", "grant", "--app", "m:a", "b" * 64, "--add", "x,y", "--remove", "z"]
    )
    assert (args.roles, args.add, args.remove) == (None, "x,y", "z")


def test_parser_accepts_every_subcommand():
    parser = build_parser()
    ref = ["--app", "m:a"]
    assert parser.parse_args(["network", "init", *ref]).network_cmd == "init"
    invite = parser.parse_args(
        ["network", "invite", *ref, "--roles", "runner,client", "--tenant", "t", "--ttl", "60"]
    )
    assert (invite.roles, invite.tenant, invite.ttl) == ("runner,client", "t", 60.0)
    assert invite.label is None
    labelled = parser.parse_args(
        ["network", "invite", *ref, "--roles", "client"]
        + ["--label", "name.phone", "--label", "kind.device"]
    )
    assert labelled.label == ["name.phone", "kind.device"]
    assert parser.parse_args(["network", "join", *ref, "stkn1.x"]).ticket == "stkn1.x"
    grant = parser.parse_args(
        ["network", "grant", *ref, "a" * 64, "--roles", "editor,reports.read"]
    )
    assert (grant.network_cmd, grant.node_id, grant.roles) == (
        "grant",
        "a" * 64,
        "editor,reports.read",
    )
    leave = parser.parse_args(["network", "leave", *ref])
    assert (leave.network_cmd, leave.discard_data) == ("leave", False)
    assert parser.parse_args(["network", "leave", *ref, "--discard-data"]).discard_data is True
    assert parser.parse_args(["network", "members", *ref]).network_cmd == "members"
    revoke = parser.parse_args(["network", "revoke", *ref, "a" * 64, "--reason", "lost"])
    assert (revoke.node_id, revoke.reason, revoke.force) == ("a" * 64, "lost", False)
    assert parser.parse_args(["network", "revoke", *ref, "a" * 64, "--force"]).force is True
    assert parser.parse_args(["network", "status", *ref]).network_cmd == "status"
    assert parser.parse_args(["network", "roles", *ref]).network_cmd == "roles"
    leases = parser.parse_args(["network", "leases", *ref, "--prefix", "network."])
    assert (leases.network_cmd, leases.prefix) == ("leases", "network.")
    assert parser.parse_args(["network", "leases", *ref]).prefix == ""
    quarantine = parser.parse_args(
        ["network", "quarantine", "discard", *ref, "--origin", "n", "--fingerprint", "f"]
    )
    assert (quarantine.action, quarantine.origin, quarantine.fingerprint) == ("discard", "n", "f")
    assert parser.parse_args(["network", "quarantine", "list", *ref]).limit == 100
    assert parser.parse_args(["network", "quarantine", "discard", *ref, "--all"]).everything
    release = parser.parse_args(["network", "release-lease", *ref, "network.x"])
    assert (release.network_cmd, release.name) == ("release-lease", "network.x")
    with pytest.raises(SystemExit):
        parser.parse_args(["network", "init"])


def test_init_then_init_again_fails(make_app, capsys):
    ref = make_app()
    code, out, _ = run(capsys, "init", "--app", ref)
    receipt = json.loads(out)
    assert code == 0 and len(receipt["network"]) == 64 and len(receipt["node"]) == 64
    code, _, err = run(capsys, "init", "--app", ref)
    assert code == 2 and json.loads(err)["error"]["code"] == "membership_invalid"


def test_invite_prints_only_the_ticket(make_app, capsys):
    ref = make_app()
    run(capsys, "init", "--app", ref)
    code, out, _ = run(capsys, "invite", "--app", ref, "--roles", "client,runner", "--ttl", "60")
    assert code == 0 and out.strip().startswith("stkn1.") and "\n" not in out.strip()


def test_invite_labels_reach_the_stored_invite(make_app, capsys):
    ref = make_app()
    run(capsys, "init", "--app", ref)
    code, _, _ = run(
        capsys,
        *["invite", "--app", ref, "--roles", "client"],
        *["--label", "name.phone", "--label", "kind.device"],
    )
    assert code == 0
    app = importlib.import_module(ref.split(":")[0]).app
    with app.database_runtime.engine.connect() as connection:
        row = connection.execute(NETWORK_INVITES_TABLE.select()).mappings().one()
    assert json.loads(row["labels"]) == ["kind.device", "name.phone"]


def test_invite_refuses_an_invalid_label(make_app, capsys):
    ref = make_app()
    run(capsys, "init", "--app", ref)
    code, _, err = run(capsys, "invite", "--app", ref, "--roles", "client", "--label", "Not Valid!")
    assert code == 2 and json.loads(err)["error"]["code"] == "network_config_invalid"


def test_invite_on_a_non_admin_node_fails(make_app, capsys):
    ref = make_app(roles=("client",))
    code, _, err = run(capsys, "invite", "--app", ref, "--roles", "client")
    assert code == 2 and json.loads(err)["error"]["code"] == "membership_invalid"


def test_members_and_status_shapes(make_app, capsys):
    ref = make_app()
    run(capsys, "init", "--app", ref)
    code, out, _ = run(capsys, "members", "--app", ref)
    members = json.loads(out)
    assert code == 0 and len(members) == 1
    assert set(members[0]) == {
        "node_id",
        "application",
        "permissions",
        "address",
        "last_seen_at",
        "path",
        "rtt_ms",
        "revoked",
        "self",
        "protocols",
        "stackemic_version",
        "application_version",
        "replication_digest",
        "release",
    }
    assert members[0]["release"] is None
    assert members[0]["protocols"] == list(PEER_PROTOCOLS)
    assert members[0]["stackemic_version"] == str(stackemic.__version__)
    assert members[0]["self"] is True and members[0]["revoked"] is False
    code, out, _ = run(capsys, "status", "--app", ref)
    status = json.loads(out)
    assert code == 0
    assert set(status) == {
        "node",
        "state",
        "reason",
        "network",
        "permissions",
        "certificate_expires_at",
        "membership",
        "nodes",
        "quarantine",
    }
    assert status["quarantine"] == []
    assert status["state"] == "joined" and status["reason"] is None
    assert status["permissions"] == ["admin"] and status["certificate_expires_at"] > 0


def _add_member(app, names: tuple[str, ...] = ("client",)) -> str:
    """Store a member that holds a certificate for ``client`` and a grant of ``names``."""

    member = "b" * 64
    with app.database_runtime.session_local() as session:
        session.execute(
            NETWORK_NODES_TABLE.insert().values(
                node_id=member,
                application="cli-network",
                permissions='["client"]',
                address=json.dumps({"node_id": member}),
                updated_at=1.0,
            )
        )
        session.execute(
            NETWORK_GRANTS_TABLE.insert().values(
                node_id=member,
                application="cli-network",
                roles=json.dumps(list(names)),
                updated_at=1.0,
            )
        )
        session.commit()
    return member


def test_grant_adds_and_removes_names(make_app, capsys):
    ref = make_app()
    run(capsys, "init", "--app", ref)
    member = _add_member(importlib.import_module(ref.split(":")[0]).app)
    code, out, _ = run(capsys, "grant", "--app", ref, member, "--add", "runner")
    receipt = json.loads(out)
    assert code == 0 and receipt["roles"] == ["client", "runner"]
    assert receipt["changed"] is True and receipt["running_node_notified"] is False
    code, out, _ = run(
        capsys, "grant", "--app", ref, member, "--add", "client", "--remove", "runner"
    )
    assert code == 0 and json.loads(out)["roles"] == ["client"]


def test_grant_without_a_change_notifies_no_running_node(make_app, capsys, no_running_node):
    ref = make_app()
    run(capsys, "init", "--app", ref)
    member = _add_member(importlib.import_module(ref.split(":")[0]).app)
    code, out, _ = run(capsys, "grant", "--app", ref, member, "--add", "client")
    receipt = json.loads(out)
    assert code == 0 and (receipt["changed"], receipt["issued_before"]) == (False, None)
    assert no_running_node == []


@pytest.mark.parametrize(
    "options",
    [(), ("--roles", "client", "--add", "runner"), ("--add", "nobody"), ("--remove", "runner")],
    ids=["none", "roles-and-add", "unknown", "not-held"],
)
def test_grant_refuses_an_invalid_change(make_app, capsys, options):
    ref = make_app()
    run(capsys, "init", "--app", ref)
    member = _add_member(importlib.import_module(ref.split(":")[0]).app)
    code, out, err = run(capsys, "grant", "--app", ref, member, *options)
    assert code == 2 and out == ""
    assert json.loads(err)["error"]["code"] == "membership_invalid"


def test_members_show_the_undeclared_names_of_a_grant(make_app, capsys):
    ref = make_app()
    run(capsys, "init", "--app", ref)
    member = _add_member(importlib.import_module(ref.split(":")[0]).app, ("client", "gone"))
    code, out, _ = run(capsys, "members", "--app", ref)
    row = {item["node_id"]: item for item in json.loads(out)}[member]
    assert code == 0 and row["granted"] == ["client", "gone"]
    assert (row["undeclared"], row["withheld"], row["pending"]) == (["gone"], {}, False)


def test_members_on_the_admin_show_granted_roles_and_pending(make_app, capsys):
    ref = make_app()
    run(capsys, "init", "--app", ref)
    app = importlib.import_module(ref.split(":")[0]).app
    member = _add_member(app)

    def shown():
        code, out, _ = run(capsys, "members", "--app", ref)
        assert code == 0
        return {row["node_id"]: row for row in json.loads(out)}

    rows = shown()
    assert (rows[member]["granted"], rows[member]["pending"]) == (["client"], False)
    assert all("granted" not in row for node, row in rows.items() if node != member)
    with app.database_runtime.session_local() as session:
        session.execute(NETWORK_GRANTS_TABLE.update().values(roles='["runner"]'))
        session.commit()
    assert shown()[member]["pending"] is True


def test_roles_issues_the_admin_certificate_again_and_status_reports_it(make_app, capsys):
    run(capsys, "init", "--app", make_app(roles=("admin", "runner")))
    ref = make_app(roles=("admin", "client", "runner"))
    code, out, _ = run(capsys, "status", "--app", ref)
    status = json.loads(out)
    assert code == 0 and status["permissions"] == ["admin", "runner"]
    assert status["configured_permissions"] == ["admin", "client", "runner"]

    code, out, _ = run(capsys, "roles", "--app", ref)
    receipt = json.loads(out)
    assert code == 0 and receipt["changed"] is True
    assert receipt["permissions"] == ["admin", "client", "runner"]
    assert set(receipt) == {"network", "node", "permissions", "expires_at", "changed"}

    code, out, _ = run(capsys, "status", "--app", ref)
    status = json.loads(out)
    assert (
        status["permissions"] == ["admin", "client", "runner"]
        and "configured_permissions" not in status
    )
    code, out, _ = run(capsys, "roles", "--app", ref)
    assert code == 0 and json.loads(out)["changed"] is False


def test_roles_on_a_non_admin_node_fails(make_app, capsys):
    ref = make_app(roles=("client",))
    code, _, err = run(capsys, "roles", "--app", ref)
    assert code == 2 and json.loads(err)["error"]["code"] == "membership_invalid"


def test_status_of_a_node_that_has_not_joined(make_app, capsys):
    ref = make_app(roles=("client",))
    code, out, _ = run(capsys, "status", "--app", ref)
    status = json.loads(out)
    assert code == 0 and status["network"] is None and status["certificate_expires_at"] is None
    assert status["state"] == "not_joined" and status["reason"] is None
    assert status["membership"] is None


def test_status_and_init_of_an_admin_whose_certificate_is_damaged(make_app, capsys):
    ref = make_app()
    run(capsys, "init", "--app", ref)
    key_dir = sys.modules[ref.split(":")[0]].app.network.key_dir
    (key_dir / "certificate.json").write_text("{not json")

    code, out, _ = run(capsys, "status", "--app", ref)
    status = json.loads(out)
    assert code == 0 and status["state"] == "membership_invalid"
    assert "certificate is malformed" in status["reason"]
    assert status["network"] is None and status["membership"] is None

    code, out, _ = run(capsys, "init", "--app", ref)
    receipt = json.loads(out)
    assert code == 0 and receipt["resigned"] is True

    code, out, _ = run(capsys, "status", "--app", ref)
    status = json.loads(out)
    assert status["state"] == "joined" and status["reason"] is None
    assert status["network"] == receipt["network"]


def test_leave_prints_the_node_id_and_removes_the_membership(make_app, capsys):
    ref = make_app(roles=("client",))
    runtime = importlib.import_module(ref.split(":")[0]).app.network
    code, _, err = run(capsys, "leave", "--app", ref)
    assert code == 2 and "has not joined a network" in json.loads(err)["error"]["message"]

    # A damaged membership can be left too: the files name a network, and no certificate loads.
    write_private_text(runtime.key_dir / "network.pub", "a" * 64)
    write_private_text(runtime.key_dir / "certificate.json", "{not json")
    code, out, _ = run(capsys, "leave", "--app", ref)
    receipt = json.loads(out)
    assert code == 0 and (receipt["node"], receipt["network"]) == (runtime.node_id, "a" * 64)
    code, out, _ = run(capsys, "status", "--app", ref)
    status = json.loads(out)
    assert (status["state"], status["node"]) == ("not_joined", runtime.node_id)


def test_leave_on_the_admin_fails(make_app, capsys):
    ref = make_app()
    run(capsys, "init", "--app", ref)
    code, _, err = run(capsys, "leave", "--app", ref, "--discard-data")
    assert code == 2 and json.loads(err)["error"]["code"] == "membership_invalid"


def test_status_of_the_admin_reports_its_membership(make_app, capsys):
    ref = make_app()
    run(capsys, "init", "--app", ref)
    code, out, _ = run(capsys, "status", "--app", ref)
    assert code == 0
    assert json.loads(out)["membership"] == {
        "state": "member",
        "reason": None,
        "revoked_at": None,
        "refused_by": None,
    }


def _revocation_count(tmp_path: Path) -> int:
    engine = create_engine(f"sqlite:///{tmp_path / 'node.db'}")
    try:
        with engine.connect() as connection:
            return connection.execute(
                text("select count(*) from _stackemic_network_revocations")
            ).scalar_one()
    finally:
        engine.dispose()


@pytest.mark.parametrize(
    "node_id",
    ["", "b" * 63, "b" * 65, "B" * 64, "g" * 64, " " + "b" * 63, "b" * 63 + "\n"],
    ids=["empty", "63-chars", "65-chars", "uppercase", "non-hex", "leading-space", "newline"],
)
def test_revoke_refuses_a_malformed_node_id_and_writes_nothing(make_app, capsys, tmp_path, node_id):
    ref = make_app()
    run(capsys, "init", "--app", ref)
    code, out, err = run(capsys, "revoke", "--app", ref, node_id, "--force")
    error = json.loads(err)["error"]
    assert code == 2 and out == ""
    assert error["code"] == "membership_invalid"
    assert "64 lowercase hexadecimal characters" in error["message"]
    assert _revocation_count(tmp_path) == 0


def test_revoke_of_an_unknown_node_requires_force(make_app, capsys, tmp_path):
    ref = make_app()
    run(capsys, "init", "--app", ref)
    code, out, err = run(capsys, "revoke", "--app", ref, "b" * 64)
    error = json.loads(err)["error"]
    assert code == 2 and out == ""
    assert error["code"] == "membership_invalid" and "--force" in error["message"]
    assert _revocation_count(tmp_path) == 0


def test_revoke_writes_one_revocation_and_one_change(make_app, capsys, tmp_path):
    ref = make_app()
    run(capsys, "init", "--app", ref)
    target = "b" * 64
    code, out, _ = run(capsys, "revoke", "--app", ref, target, "--reason", "lost", "--force")
    receipt = json.loads(out)
    assert code == 0 and receipt["node_id"] == target and receipt["reason"] == "lost"
    engine = create_engine(f"sqlite:///{tmp_path / 'node.db'}")
    with engine.connect() as connection:
        assert (
            connection.execute(
                text("select count(*) from _stackemic_network_revocations")
            ).scalar_one()
            == 1
        )
        assert connection.execute(text("select count(*) from _stackemic_changes")).scalar_one() == 1
    engine.dispose()
    code, out, _ = run(capsys, "members", "--app", ref)
    assert code == 0


def test_revoke_reports_whether_a_running_node_was_notified(make_app, capsys, monkeypatch):
    ref = make_app()
    run(capsys, "init", "--app", ref)
    code, out, _ = run(capsys, "revoke", "--app", ref, "b" * 64, "--force")
    assert code == 0 and json.loads(out)["running_node_notified"] is False
    monkeypatch.setattr(ApplicationRuntimeClient, "notify_network_revocation", lambda self: True)
    code, out, _ = run(capsys, "revoke", "--app", ref, "c" * 64, "--force")
    assert code == 0 and json.loads(out)["running_node_notified"] is True


def test_disabled_network_and_bad_ticket_report_json_errors(make_app, capsys):
    ref = make_app(enabled=False, name="plain")
    code, _, err = run(capsys, "status", "--app", ref)
    assert code == 2 and json.loads(err)["error"]["code"] == "network_config_invalid"
    ref = make_app(name="joiner", roles=("client",))
    code, _, err = run(capsys, "join", "--app", ref, "garbage")
    assert code == 2 and json.loads(err)["error"]["code"] == "protocol_invalid"


def _hold_lease(ref: str, name: str = "network.reports") -> None:
    """Grant a lease to a stand-in node, as the admin authority would."""

    from stackemic.runtime.leases.authority import LeaseAuthority, TableLeaseStore
    from stackemic.runtime.leases.clock import ManualClock
    from stackemic.tooling.commands.run_loader import load_stackemic_instance

    instance = load_stackemic_instance(ref)
    runtime = instance.network
    authority = LeaseAuthority(TableLeaseStore(runtime), clock=ManualClock(), grace_seconds=2.0)
    assert authority.acquire(runtime.application, name, "b" * 64, "r" * 32, 30.0, {"k": 1})


def test_leases_lists_a_held_lease(make_app, capsys):
    ref = make_app()
    run(capsys, "init", "--app", ref)
    code, out, _ = run(capsys, "leases", "--app", ref)
    assert code == 0 and json.loads(out) == []
    _hold_lease(ref)
    code, out, _ = run(capsys, "leases", "--app", ref)
    (view,) = json.loads(out)
    assert code == 0
    assert (view["name"], view["token"], view["holder"], view["metadata"]) == (
        "network.reports",
        1,
        "b" * 64,
        {"k": 1},
    )
    code, out, _ = run(capsys, "leases", "--app", ref, "--prefix", "other.")
    assert code == 0 and json.loads(out) == []


def test_release_lease_on_the_admin_increments_the_token(make_app, capsys):
    ref = make_app()
    run(capsys, "init", "--app", ref)
    _hold_lease(ref)
    code, out, _ = run(capsys, "release-lease", "--app", ref, "network.reports")
    record = json.loads(out)
    assert code == 0
    assert (record["name"], record["token"], record["holder"]) == ("network.reports", 2, None)
    code, out, _ = run(capsys, "leases", "--app", ref)
    (view,) = json.loads(out)
    assert (view["token"], view["holder"]) == (2, None)


def test_release_lease_of_an_unknown_lease_fails(make_app, capsys):
    ref = make_app()
    run(capsys, "init", "--app", ref)
    code, _, err = run(capsys, "release-lease", "--app", ref, "network.missing")
    assert code == 2 and json.loads(err)["error"]["code"] == "lease_not_found"


def test_release_lease_on_another_node_fails(make_app, capsys):
    ref = make_app(roles=("client",))
    code, _, err = run(capsys, "release-lease", "--app", ref, "network.reports")
    error = json.loads(err)["error"]
    assert code == 2
    assert error["code"] == "membership_invalid"
    assert error["message"] == "Only the network admin can release a lease."


def park(tmp_path: Path, origin: str, seq: int, *, fingerprint: str, reason: str) -> None:
    """Write one waiting change into the quarantine of the node database."""

    engine = create_engine(f"sqlite:///{tmp_path / 'node.db'}")
    change = {"op": "update", "schema_fingerprint": fingerprint, "table_name": "cli_notes"}
    with engine.begin() as connection:
        connection.execute(
            text(
                "INSERT INTO _stackemic_replica_quarantine (origin_node, origin_seq, change, "
                "reason, table_name, primary_key, first_seen_at, attempts, next_attempt_at) "
                "VALUES (:origin, :seq, :change, :reason, 'cli_notes', 'r1', 100.0, 0, 100.0)"
            ),
            {"origin": origin, "seq": seq, "change": json.dumps(change), "reason": reason},
        )
    engine.dispose()


def test_quarantine_lists_summarises_and_discards_a_selection(make_app, capsys, tmp_path):
    ref = make_app()
    run(capsys, "init", "--app", ref)
    origin = "a" * 64
    park(tmp_path, origin, 1, fingerprint="old", reason="schema_mismatch")
    park(tmp_path, origin, 2, fingerprint="new", reason="blocked")
    code, out, _ = run(capsys, "quarantine", "list", "--app", ref, "--origin", origin)
    listed = json.loads(out)
    assert code == 0
    assert [(item["sequence"], item["reason"], item["schema_fingerprint"]) for item in listed] == [
        (1, "schema_mismatch", "old"),
        (2, "blocked", "new"),
    ]
    code, out, _ = run(capsys, "status", "--app", ref)
    (summary,) = json.loads(out)["quarantine"]
    assert summary["origin"] == origin and summary["waiting"] == 2
    assert summary["reasons"] == {"blocked": 1, "schema_mismatch": 1}
    code, _, err = run(capsys, "quarantine", "discard", "--app", ref)
    assert code == 2 and json.loads(err)["error"]["code"] == "quarantine_selection_required"
    code, out, _ = run(capsys, "quarantine", "discard", "--app", ref, "--fingerprint", "old")
    assert code == 0 and json.loads(out) == {"discarded": 1}
    code, out, _ = run(capsys, "quarantine", "list", "--app", ref)
    assert [item["sequence"] for item in json.loads(out)] == [2]
    code, out, _ = run(capsys, "quarantine", "discard", "--app", ref, "--all")
    assert json.loads(out) == {"discarded": 1}
