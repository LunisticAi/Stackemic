"""Applying remote changes: idempotence, ownership, last-writer-wins, quarantine."""

from __future__ import annotations

import dataclasses
import hashlib
import json
import time
from datetime import datetime
from typing import Any, Optional

import pytest
from sqlalchemy import event, select
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from stackemic import BaseModel, Stack
from stackemic.mesh import LocalNetwork
from stackemic.mesh.certificates import issue_certificate
from stackemic.mesh.hlc import Hlc
from stackemic.mesh.identity import ADMIN_ID_FILE, public_id
from stackemic.mesh.schema import (
    CHANGES_TABLE,
    LEASES_TABLE,
    NETWORK_CERTIFICATES_TABLE,
    NETWORK_NODES_TABLE,
    NETWORK_REVOCATIONS_TABLE,
    NETWORK_STATE_TABLE,
    REPLICA_COLUMNS_TABLE,
    REPLICA_CURSORS_TABLE,
    REPLICA_QUARANTINE_TABLE,
    REPLICA_ROWS_TABLE,
)
from stackemic.mesh.values import encode_value
from stackemic.runtime.network.replication import apply as apply_module
from stackemic.runtime.network.replication import quarantine as limits
from stackemic.runtime.network.replication import sync
from stackemic.runtime.network.replication.apply import apply_batch, retry_quarantine
from stackemic.runtime.network.replication.capture import applying
from stackemic.runtime.network.replication.cursors import Cursor, load_cursor
from stackemic.runtime.network.replication.signing import seal
from stackemic.schema import Column, ForeignKeyConstraint, String
from stackemic.security.files import write_private_text

from .network_support import build_app, fast_network

SEEDS: dict[str, bytes] = {}


def node_id(label: str) -> str:
    """A real node key per label, so that changes carry valid origin signatures."""

    seed = hashlib.sha256(label.encode()).digest()
    identity_ = public_id(seed)
    SEEDS[identity_] = seed
    return identity_


A, B, C, ADMIN = node_id("a"), node_id("b"), node_id("c"), node_id("d")
BASE_MS = int(time.time() * 1000)
STAMP = encode_value(datetime(2026, 1, 1, 12, 0, 0))


class ApplyOwned(BaseModel):
    __tablename__ = "apply_owned"

    title: str = ""
    body: str = ""


class ApplyShared(BaseModel):
    __tablename__ = "apply_shared"

    title: str = ""
    body: str = ""


class ApplyTenanted(BaseModel):
    __tablename__ = "apply_tenanted"
    __tenant_key__ = "tenant_id"

    tenant_id: Optional[str] = None
    title: str = ""
    body: str = ""


class ApplyParent(BaseModel):
    __tablename__ = "apply_parents"

    label: str = Column(String(64), nullable=False)


class ApplyChild(BaseModel):
    __tablename__ = "apply_children"

    parent_id: str = Column(String(36), nullable=False)
    label: str = Column(String(64), nullable=False)

    __constraints__ = [
        ForeignKeyConstraint(
            ["parent_id"],
            ["apply_parents.id"],
            name="fk_apply_children_parent",
        )
    ]


STACKS = [
    Stack(ApplyOwned),
    Stack(ApplyShared),
    Stack(ApplyTenanted),
    Stack(ApplyParent),
    Stack(ApplyChild),
]
REPLICATE = {
    ApplyOwned: "owner",
    ApplyShared: "multi_writer",
    ApplyTenanted: "multi_writer",
    ApplyParent: "owner",
    ApplyChild: "owner",
}


def make_app(tmp_path, name="apply", **overrides):
    """An app whose address book holds a certificate for every test origin."""

    app = build_app(
        tmp_path,
        name,
        fast_network(LocalNetwork(), scopes=REPLICATE, **overrides),
        stacks=STACKS,
    )
    app.network.network_id = public_id(NETWORK_SEED)
    for member in (A, B, C, ADMIN):
        certify(app, member, tenant=None)
    return app


NETWORK_SEED = hashlib.sha256(b"apply-network").digest()


@pytest.fixture
def app(tmp_path):
    value = make_app(tmp_path)
    yield value
    value.database_runtime.engine.dispose()


def clock(offset: int, counter: int = 0, node: str = A) -> str:
    return Hlc(BASE_MS + offset, counter, node).encode()


def base(pk: str, **values: Any) -> dict[str, Any]:
    return {"id": pk, "created_at": STAMP, "updated_at": STAMP, **values}


def full(pk: str, **values: Any) -> dict[str, Any]:
    return base(pk, **{"title": "", "body": "", **values})


def change(
    app,
    table: str,
    op: str,
    pk: str,
    columns: dict[str, Any],
    *,
    seq: int,
    at: int,
    origin: str = A,
    fingerprint: str | None = None,
    tenant: str | None = None,
    signed_by: bytes | None = None,
    txn: Any = None,
) -> dict[str, Any]:
    """A signed change; ``signed_by`` overrides the key of ``origin`` (to forge a change).

    ``txn`` is the transaction ID on the wire (the sequence by default); it is not signed.
    """

    entry = app.network.replication_plan.get(table)
    unsigned = {
        "origin_node": origin,
        "origin_seq": seq,
        "hlc": clock(at, node=origin),
        "tenant": tenant,
        "table_name": table,
        "primary_key": pk,
        "op": op,
        "columns": columns,
        "schema_fingerprint": fingerprint or entry.fingerprint,
    }
    sealed = seal(signed_by or SEEDS[origin], unsigned)
    return {**sealed, "txn": seq if txn is None else txn}


def certify(
    app, node: str, *, tenant: str | None, permissions: tuple[str, ...] = ("runner",)
) -> None:
    """Store the verified membership certificate of ``node``, as a hello does."""

    certificate = issue_certificate(
        network_seed=NETWORK_SEED,
        node=node,
        application=app.network.application,
        permissions=permissions,
        tenant=tenant,
        ttl_seconds=3600.0,
        now=time.time(),
    )
    with app.database_runtime.engine.begin() as connection:
        connection.execute(
            sqlite_insert(NETWORK_CERTIFICATES_TABLE)
            .values(node_id=node, certificate=certificate.to_json(), updated_at=time.time())
            .on_conflict_do_update(
                index_elements=["node_id"], set_={"certificate": certificate.to_json()}
            )
        )


CHANGE_FIELDS = (
    "origin_node",
    "origin_seq",
    "hlc",
    "tenant",
    "table_name",
    "primary_key",
    "op",
    "columns",
    "schema_fingerprint",
)


def altered(signed: dict[str, Any], **fields: Any) -> dict[str, Any]:
    """``signed`` with some fields replaced and a fresh signature of the same origin."""

    unsigned = {name: signed[name] for name in CHANGE_FIELDS}
    unsigned.update(fields)
    return seal(SEEDS[unsigned["origin_node"]], unsigned)


def table_rows(app, model) -> dict[str, dict[str, Any]]:
    with app.database_runtime.engine.connect() as connection:
        return {
            row["id"]: dict(row) for row in connection.execute(select(model.__table__)).mappings()
        }


def meta(app, table):
    with app.database_runtime.engine.connect() as connection:
        return list(
            connection.execute(select(table).order_by(*table.primary_key.columns)).mappings()
        )


def quarantine(app):
    return {
        (row["origin_node"], row["origin_seq"]): row for row in meta(app, REPLICA_QUARANTINE_TABLE)
    }


def test_duplicate_change_is_skipped(app) -> None:
    insert = change(app, "apply_owned", "insert", "r1", full("r1", title="one"), seq=1, at=10)
    assert apply_batch(app.network, [insert]).applied == 1
    again = apply_batch(app.network, [insert])
    assert (again.applied, again.quarantined) == (0, 0)
    assert len(table_rows(app, ApplyOwned)) == 1
    assert len(meta(app, CHANGES_TABLE)) == 1


def test_owner_insert_update_delete(app) -> None:
    result = apply_batch(
        app.network,
        [
            change(app, "apply_owned", "insert", "r1", full("r1", title="one"), seq=1, at=10),
            change(app, "apply_owned", "update", "r1", {"title": "two"}, seq=2, at=20),
        ],
    )
    assert (result.applied, result.quarantined) == (2, 0)
    row = table_rows(app, ApplyOwned)["r1"]
    assert (row["title"], row["body"]) == ("two", "")
    (replica,) = meta(app, REPLICA_ROWS_TABLE)
    assert (replica["owner_node"], replica["deleted"]) == (A, False)
    assert replica["hlc"] == clock(10)
    apply_batch(app.network, [change(app, "apply_owned", "delete", "r1", {}, seq=3, at=30)])
    assert table_rows(app, ApplyOwned) == {}
    (replica,) = meta(app, REPLICA_ROWS_TABLE)
    assert (replica["deleted"], replica["hlc"]) == (True, clock(30))
    stored = meta(app, CHANGES_TABLE)
    assert [(row["origin_node"], row["origin_seq"], row["op"]) for row in stored] == [
        (A, 1, "insert"),
        (A, 2, "update"),
        (A, 3, "delete"),
    ]
    assert json.loads(stored[1]["columns"]) == {"title": "two"}
    assert stored[1]["hlc"] == clock(20)


def test_update_and_delete_from_a_non_owner_are_discarded(app) -> None:
    apply_batch(
        app.network,
        [change(app, "apply_owned", "insert", "r1", full("r1", title="one"), seq=1, at=10)],
    )
    result = apply_batch(
        app.network,
        [
            change(app, "apply_owned", "update", "r1", {"title": "hijack"}, seq=1, at=20, origin=B),
            change(app, "apply_owned", "delete", "r1", {}, seq=2, at=30, origin=B),
        ],
    )
    assert (result.applied, result.quarantined) == (2, 0)
    assert table_rows(app, ApplyOwned)["r1"]["title"] == "one"
    assert meta(app, REPLICA_ROWS_TABLE)[0]["owner_node"] == A


def test_owner_conflict_is_quarantined(app) -> None:
    apply_batch(
        app.network,
        [change(app, "apply_owned", "insert", "r1", full("r1", title="one"), seq=1, at=10)],
    )
    result = apply_batch(
        app.network,
        [
            change(
                app, "apply_owned", "insert", "r1", full("r1", title="two"), seq=1, at=20, origin=B
            )
        ],
    )
    assert (result.applied, result.quarantined) == (0, 1)
    row = quarantine(app)[(B, 1)]
    assert (row["reason"], row["attempts"]) == ("owner_conflict", 0)
    assert json.loads(row["change"])["columns"]["title"] == "two"
    assert table_rows(app, ApplyOwned)["r1"]["title"] == "one"


def shared_state(app):
    return table_rows(app, ApplyShared), {
        (row["primary_key"], row["column_name"]): row["hlc"]
        for row in meta(app, REPLICA_COLUMNS_TABLE)
    }


def converge(app, changes):
    for item in changes:
        apply_batch(app.network, [item])
    retry_quarantine(app.network)
    retry_quarantine(app.network)
    return shared_state(app)


def test_multi_writer_columns_merge_in_both_arrival_orders(tmp_path) -> None:
    first = make_app(tmp_path, "first")
    second = make_app(tmp_path, "second")
    try:
        sequence = lambda app: [  # noqa: E731
            change(
                app, "apply_shared", "insert", "r1", full("r1", title="t1", body="b1"), seq=1, at=10
            ),
            change(app, "apply_shared", "update", "r1", {"title": "t2"}, seq=1, at=20, origin=B),
            change(app, "apply_shared", "update", "r1", {"body": "b3"}, seq=1, at=30, origin=C),
            change(app, "apply_shared", "update", "r1", {"title": "t0"}, seq=2, at=15, origin=B),
        ]
        forward = converge(first, sequence(first))
        backward = converge(second, list(reversed(sequence(second))))
    finally:
        first.database_runtime.engine.dispose()
        second.database_runtime.engine.dispose()
    assert forward == backward
    rows, columns = forward
    assert (rows["r1"]["title"], rows["r1"]["body"]) == ("t2", "b3")
    assert columns[("r1", "title")] == clock(20, node=B)
    assert columns[("r1", "body")] == clock(30, node=C)


@pytest.mark.parametrize(
    "order", [(0, 1, 2, 3), (3, 2, 1, 0), (1, 3, 0, 2), (2, 3, 1, 0), (3, 0, 2, 1)]
)
def test_delete_wins_over_older_and_newer_updates_in_any_order(tmp_path, order) -> None:
    app = make_app(tmp_path)
    try:
        items = [
            change(app, "apply_shared", "insert", "r1", full("r1", title="t1"), seq=1, at=10),
            change(app, "apply_shared", "update", "r1", {"title": "older"}, seq=1, at=15, origin=B),
            change(app, "apply_shared", "delete", "r1", {}, seq=2, at=20),
            change(app, "apply_shared", "update", "r1", {"title": "newer"}, seq=2, at=25, origin=B),
        ]
        rows, _ = converge(app, [items[index] for index in order])
        (replica,) = meta(app, REPLICA_ROWS_TABLE)
    finally:
        app.database_runtime.engine.dispose()
    assert rows == {}
    assert (replica["deleted"], replica["hlc"]) == (True, clock(20))


@pytest.mark.parametrize("order", [(0, 1, 2), (2, 1, 0), (1, 0, 2), (1, 2, 0)])
def test_newer_insert_resurrects_a_deleted_row_in_any_order(tmp_path, order) -> None:
    app = make_app(tmp_path)
    try:
        items = [
            change(app, "apply_shared", "insert", "r1", full("r1", title="life0"), seq=1, at=10),
            change(app, "apply_shared", "delete", "r1", {}, seq=2, at=20),
            change(app, "apply_shared", "insert", "r1", full("r1", title="life1"), seq=3, at=30),
        ]
        rows, _ = converge(app, [items[index] for index in order])
        (replica,) = meta(app, REPLICA_ROWS_TABLE)
    finally:
        app.database_runtime.engine.dispose()
    assert rows["r1"]["title"] == "life1"
    assert (replica["deleted"], replica["hlc"]) == (False, clock(30))


def test_foreign_key_child_before_parent_in_one_batch(app) -> None:
    result = apply_batch(
        app.network,
        [
            change(
                app,
                "apply_children",
                "insert",
                "c1",
                base("c1", parent_id="p1", label="child"),
                seq=1,
                at=10,
            ),
            change(app, "apply_parents", "insert", "p1", base("p1", label="parent"), seq=2, at=11),
        ],
    )
    assert (result.applied, result.quarantined) == (2, 0)
    assert table_rows(app, ApplyChild)["c1"]["parent_id"] == "p1"


def test_integrity_failure_quarantines_only_the_bad_change(app) -> None:
    result = apply_batch(
        app.network,
        [
            change(app, "apply_owned", "insert", "ok1", full("ok1", title="a"), seq=1, at=10),
            change(
                app,
                "apply_children",
                "insert",
                "orphan",
                base("orphan", parent_id="missing", label="x"),
                seq=2,
                at=11,
            ),
            change(app, "apply_owned", "insert", "ok2", full("ok2", title="b"), seq=3, at=12),
        ],
    )
    assert (result.applied, result.quarantined) == (2, 1)
    assert set(table_rows(app, ApplyOwned)) == {"ok1", "ok2"}
    assert quarantine(app)[(A, 2)]["reason"] == "integrity"
    assert table_rows(app, ApplyChild) == {}


def test_schema_mismatch_is_quarantined_then_applied_after_retry(app) -> None:
    item = change(
        app,
        "apply_owned",
        "insert",
        "r1",
        full("r1", title="x"),
        seq=1,
        at=10,
        fingerprint="0" * 64,
    )
    result = apply_batch(app.network, [item])
    assert (result.applied, result.quarantined) == (0, 1)
    assert quarantine(app)[(A, 1)]["reason"] == "schema_mismatch"
    assert table_rows(app, ApplyOwned) == {}
    retried = retry_quarantine(app.network)
    assert (retried.applied, retried.quarantined) == (0, 1)
    assert quarantine(app)[(A, 1)]["attempts"] == 1
    plan = app.network.replication_plan
    plan.tables["apply_owned"] = dataclasses.replace(
        plan.tables["apply_owned"], fingerprint="0" * 64
    )
    # The row failed once, so it waits; the retry that follows the repair comes later.
    assert retry_quarantine(app.network) == apply_module.ApplyResult()
    retried = retry_quarantine(app.network, now=time.time() + limits.BACKOFF_MAX_SECONDS)
    assert (retried.applied, retried.quarantined) == (1, 0)
    assert quarantine(app) == {}
    assert table_rows(app, ApplyOwned)["r1"]["title"] == "x"


def test_unknown_table_and_unknown_column_are_quarantined(app) -> None:
    unknown = altered(
        change(app, "apply_owned", "insert", "r1", full("r1"), seq=1, at=10),
        table_name="no_such_table",
    )
    column = change(app, "apply_owned", "insert", "r2", full("r2", nonsense="x"), seq=2, at=11)
    result = apply_batch(app.network, [unknown, column])
    assert result.quarantined == 2
    assert quarantine(app)[(A, 1)]["reason"] == "unknown_table"
    assert quarantine(app)[(A, 2)]["reason"] == "schema_mismatch"


def test_clock_drift_is_quarantined(app) -> None:
    far = change(app, "apply_owned", "insert", "r1", full("r1"), seq=1, at=3_600_000)
    result = apply_batch(app.network, [far])
    assert (result.applied, result.quarantined) == (0, 1)
    assert quarantine(app)[(A, 1)]["reason"] == "clock_drift"
    assert table_rows(app, ApplyOwned) == {}


def test_invalid_change_is_quarantined(app) -> None:
    bad = altered(
        change(app, "apply_owned", "insert", "r1", full("r1"), seq=1, at=10), hlc="not a clock"
    )
    worse = altered(
        change(app, "apply_owned", "insert", "r2", full("r2"), seq=2, at=10),
        columns={"id": "r2", "title": {"$t": "unknown", "v": "x"}},
    )
    result = apply_batch(app.network, [bad, worse])
    assert result.quarantined == 2
    assert {row["reason"] for row in quarantine(app).values()} == {"invalid_change"}


def test_a_clock_that_does_not_order_like_the_clock_or_names_another_node_is_refused(app) -> None:
    """Apply compares clocks as text, so a member must not sign a clock in another form.

    ``9_00000000000`` reads as a wall time in 1998, which passes the drift check, but as text it
    beats every real clock until 2286. A clock with the node of another origin can equal a clock
    of that origin, and an exact tie keeps whichever change arrived first.
    """

    apply_batch(
        app.network,
        [
            change(app, "apply_shared", "insert", "r1", full("r1", title="honest"), seq=1, at=10),
            change(app, "apply_shared", "insert", "r2", full("r2", title="honest"), seq=2, at=10),
        ],
    )
    pinned = altered(
        change(app, "apply_shared", "update", "r1", {"title": "pinned"}, seq=3, at=20),
        hlc="9_00000000000-000000-" + A,
    )
    borrowed = altered(
        change(app, "apply_shared", "update", "r2", {"title": "borrowed"}, seq=4, at=20),
        hlc=clock(20, node=B),
    )
    result = apply_batch(app.network, [pinned, borrowed])
    assert (result.applied, result.quarantined) == (0, 2)
    assert {row["reason"] for row in quarantine(app).values()} == {"invalid_change"}
    assert {pk: row["title"] for pk, row in table_rows(app, ApplyShared).items()} == {
        "r1": "honest",
        "r2": "honest",
    }


def test_quarantined_change_blocks_later_changes_of_the_same_row(app) -> None:
    first = change(
        app,
        "apply_owned",
        "insert",
        "r1",
        full("r1", title="one"),
        seq=1,
        at=10,
        fingerprint="0" * 64,
    )
    second = change(app, "apply_owned", "update", "r1", {"title": "two"}, seq=2, at=20)
    other = change(app, "apply_owned", "insert", "r2", full("r2"), seq=3, at=30)
    result = apply_batch(app.network, [first, second, other])
    assert (result.applied, result.quarantined) == (1, 2)
    assert quarantine(app)[(A, 2)]["reason"] == "blocked"
    assert set(table_rows(app, ApplyOwned)) == {"r2"}
    held = quarantine(app)[(A, 1)]
    repaired = altered(
        json.loads(held["change"]),
        schema_fingerprint=app.network.replication_plan.get("apply_owned").fingerprint,
    )
    with app.database_runtime.engine.begin() as connection:
        connection.execute(
            REPLICA_QUARANTINE_TABLE.update()
            .where(REPLICA_QUARANTINE_TABLE.c.origin_seq == 1)
            .values(change=json.dumps(repaired))
        )
    retried = retry_quarantine(app.network)
    assert (retried.applied, retried.quarantined) == (2, 0)
    assert table_rows(app, ApplyOwned)["r1"]["title"] == "two"
    assert quarantine(app) == {}


def test_applied_changes_do_not_create_local_changes(app) -> None:
    apply_batch(
        app.network,
        [
            change(app, "apply_owned", "insert", "r1", full("r1"), seq=1, at=10),
            change(app, "apply_shared", "insert", "s1", full("s1"), seq=2, at=11),
        ],
    )
    assert {row["origin_node"] for row in meta(app, CHANGES_TABLE)} == {A}
    (state,) = meta(app, NETWORK_STATE_TABLE)
    assert state["next_seq"] == 1


def test_remote_clock_is_observed(app) -> None:
    apply_batch(
        app.network, [change(app, "apply_owned", "insert", "r1", full("r1"), seq=1, at=5_000)]
    )
    (state,) = meta(app, NETWORK_STATE_TABLE)
    assert state["hlc"] > clock(5_000)
    assert state["hlc"].endswith(app.network.node_id)


def test_tenant_and_schema_fingerprint_are_stored_with_the_change(app) -> None:
    certify(app, A, tenant="t1")
    apply_batch(
        app.network,
        [change(app, "apply_owned", "insert", "r1", full("r1"), seq=1, at=10, tenant="t1")],
    )
    (stored,) = meta(app, CHANGES_TABLE)
    assert stored["tenant"] == "t1"
    assert (
        stored["schema_fingerprint"] == app.network.replication_plan.get("apply_owned").fingerprint
    )


REVOCATIONS = NETWORK_REVOCATIONS_TABLE.name


def know_admin(app, node_id: str = ADMIN) -> None:
    """Record ``node_id`` as the network admin, as ``network init`` and a join do."""

    write_private_text(app.network.key_dir / ADMIN_ID_FILE, node_id)


def book_row(app, node_id: str, permissions=("admin",)) -> None:
    """Add an address-book row such as a heartbeat peer list would create (no certificate)."""

    with app.database_runtime.engine.begin() as connection:
        connection.execute(
            NETWORK_NODES_TABLE.delete().where(NETWORK_NODES_TABLE.c.node_id == node_id)
        )
        connection.execute(
            NETWORK_NODES_TABLE.insert().values(
                node_id=node_id,
                application="apply",
                permissions=json.dumps(list(permissions)),
                address=json.dumps({"node_id": node_id, "relay_url": None, "direct_addresses": []}),
                last_seen_at=None,
                path=None,
                rtt_ms=None,
                updated_at=time.time(),
            )
        )


def gossip_node(app, node_id: str, permissions=("admin",), certificate: str | None = None) -> None:
    """Replace what the node knows of ``node_id`` by a gossiped row and, optionally, a certificate."""

    book_row(app, node_id, permissions)
    with app.database_runtime.engine.begin() as connection:
        connection.execute(
            NETWORK_CERTIFICATES_TABLE.delete().where(
                NETWORK_CERTIFICATES_TABLE.c.node_id == node_id
            )
        )
        if certificate is not None:
            connection.execute(
                NETWORK_CERTIFICATES_TABLE.insert().values(
                    node_id=node_id, certificate=certificate, updated_at=time.time()
                )
            )


def revocation(app, op: str, pk: str, *, seq: int, origin: str, node: str = "e" * 64):
    columns = (
        {}
        if op == "delete"
        else {
            "id": pk,
            "node_id": node,
            "issued_before": None,
            "reason": "r",
            "revoked_at": 1.5,
        }
    )
    if op == "update":
        columns = {"reason": "changed"}
    return change(app, REVOCATIONS, op, pk, columns, seq=seq, at=10 + seq, origin=origin)


def revocation_rows(app):
    with app.database_runtime.engine.connect() as connection:
        return list(connection.execute(select(NETWORK_REVOCATIONS_TABLE)).mappings())


def test_revocation_from_the_admin_is_applied(app) -> None:
    know_admin(app)
    result = apply_batch(app.network, [revocation(app, "insert", "rv1", seq=1, origin=ADMIN)])
    assert (result.applied, result.quarantined) == (1, 0)
    (row,) = revocation_rows(app)
    assert (row["id"], row["node_id"], row["reason"]) == ("rv1", "e" * 64, "r")
    revoked, _ = app.network.revocations()
    assert revoked == {"e" * 64}


def test_revocation_from_another_node_is_discarded(app) -> None:
    know_admin(app)
    result = apply_batch(app.network, [revocation(app, "insert", "rv1", seq=1, origin=B)])
    assert (result.applied, result.quarantined) == (1, 0)
    assert revocation_rows(app) == []
    assert meta(app, CHANGES_TABLE)[0]["origin_node"] == B


def test_revocation_updates_and_deletes_are_discarded_for_every_origin(app) -> None:
    know_admin(app)
    apply_batch(app.network, [revocation(app, "insert", "rv1", seq=1, origin=ADMIN)])
    result = apply_batch(
        app.network,
        [
            revocation(app, "update", "rv1", seq=2, origin=ADMIN),
            revocation(app, "delete", "rv1", seq=3, origin=ADMIN),
            revocation(app, "delete", "rv1", seq=1, origin=B),
        ],
    )
    assert (result.applied, result.quarantined) == (3, 0)
    (row,) = revocation_rows(app)
    assert row["reason"] == "r"


def test_revocation_waits_while_the_admin_is_unknown(app) -> None:
    result = apply_batch(app.network, [revocation(app, "insert", "rv1", seq=1, origin=ADMIN)])
    assert (result.applied, result.quarantined) == (0, 1)
    assert quarantine(app)[(ADMIN, 1)]["reason"] == "unknown_admin"
    know_admin(app)
    retried = retry_quarantine(app.network)
    assert (retried.applied, retried.quarantined) == (1, 0)
    assert len(revocation_rows(app)) == 1


def test_a_gossiped_admin_row_without_certificate_is_not_the_admin(app) -> None:
    know_admin(app)
    gossip_node(app, B, permissions=("admin",))
    result = apply_batch(app.network, [revocation(app, "insert", "rv1", seq=1, origin=B)])
    assert (result.applied, result.quarantined) == (0, 1)
    assert quarantine(app)[(B, 1)]["reason"] == "unknown_origin"
    assert revocation_rows(app) == []
    certify(app, B, tenant=None)
    assert retry_quarantine(app.network).applied == 1
    assert revocation_rows(app) == []


def test_a_gossiped_admin_role_does_not_replace_the_admin_id(app) -> None:
    certify(app, ADMIN, tenant=None)
    book_row(app, ADMIN, permissions=("client",))
    with app.database_runtime.engine.begin() as connection:
        connection.execute(
            NETWORK_NODES_TABLE.update()
            .where(NETWORK_NODES_TABLE.c.node_id == ADMIN)
            .values(permissions=json.dumps(["admin"]))
        )
    result = apply_batch(app.network, [revocation(app, "insert", "rv1", seq=1, origin=ADMIN)])
    assert (result.applied, result.quarantined) == (0, 1)
    assert quarantine(app)[(ADMIN, 1)]["reason"] == "unknown_admin"
    assert revocation_rows(app) == []


# ----------------------------------------------------------------- authenticity


def test_a_change_with_a_forged_origin_is_discarded(app) -> None:
    forged = change(
        app, "apply_owned", "insert", "r1", full("r1"), seq=1, at=10, origin=A, signed_by=SEEDS[B]
    )
    result = apply_batch(app.network, [forged])
    assert (result.applied, result.quarantined) == (0, 0)
    assert table_rows(app, ApplyOwned) == {}
    assert meta(app, CHANGES_TABLE) == []
    assert quarantine(app) == {}


def test_a_change_without_a_valid_signature_is_discarded(app) -> None:
    good = change(app, "apply_owned", "insert", "r1", full("r1", title="one"), seq=1, at=10)
    tampered = {**good, "columns": {**good["columns"], "title": "evil"}}
    unsigned = {key: value for key, value in good.items() if key != "signature"}
    garbled = {**good, "signature": "!!not base64!!"}
    retargeted = {**good, "origin_seq": 2}
    result = apply_batch(app.network, [tampered, unsigned, garbled, retargeted])
    assert (result.applied, result.quarantined) == (0, 0)
    assert table_rows(app, ApplyOwned) == {}
    assert meta(app, CHANGES_TABLE) == []
    assert quarantine(app) == {}
    assert apply_batch(app.network, [good]).applied == 1


def test_a_forged_delete_from_another_node_cannot_remove_a_row(app) -> None:
    apply_batch(app.network, [change(app, "apply_owned", "insert", "r1", full("r1"), seq=1, at=10)])
    forged = change(
        app, "apply_owned", "delete", "r1", {}, seq=2, at=20, origin=A, signed_by=SEEDS[B]
    )
    assert apply_batch(app.network, [forged]).applied == 0
    assert set(table_rows(app, ApplyOwned)) == {"r1"}


def test_a_revocation_forged_in_the_name_of_the_admin_is_discarded(app) -> None:
    know_admin(app)
    forged = change(
        app,
        REVOCATIONS,
        "insert",
        "rv1",
        {"id": "rv1", "node_id": "e" * 64, "issued_before": None, "reason": "r", "revoked_at": 1.5},
        seq=1,
        at=11,
        origin=ADMIN,
        signed_by=SEEDS[B],
    )
    result = apply_batch(app.network, [forged])
    assert (result.applied, result.quarantined) == (0, 0)
    assert revocation_rows(app) == []


def test_a_change_of_a_tenant_the_certificate_does_not_allow_is_discarded(app) -> None:
    certify(app, A, tenant="t1")
    result = apply_batch(
        app.network,
        [
            change(
                app,
                "apply_tenanted",
                "insert",
                "r1",
                full("r1", tenant_id="t2"),
                seq=1,
                at=10,
                tenant="t2",
            ),
            change(
                app,
                "apply_tenanted",
                "insert",
                "r2",
                full("r2", tenant_id="t1"),
                seq=2,
                at=11,
                tenant="t1",
            ),
            change(app, "apply_tenanted", "insert", "r3", full("r3"), seq=3, at=12, tenant=None),
        ],
    )
    assert (result.applied, result.quarantined) == (3, 0)
    assert set(table_rows(app, ApplyTenanted)) == {"r2"}
    # The refused change is stored so that the version vector moves past it.
    assert [row["origin_seq"] for row in meta(app, CHANGES_TABLE)] == [1, 2, 3]


def test_a_certificate_without_tenant_may_write_any_tenant(app) -> None:
    certify(app, A, tenant=None)
    result = apply_batch(
        app.network,
        [change(app, "apply_owned", "insert", "r1", full("r1"), seq=1, at=10, tenant="t9")],
    )
    assert result.applied == 1


def test_a_change_from_an_origin_without_certificate_waits_whatever_its_tenant(app) -> None:
    stranger = node_id("stranger")
    result = apply_batch(
        app.network,
        [
            change(app, "apply_owned", "insert", "r1", full("r1"), seq=1, at=10, origin=stranger),
            change(
                app,
                "apply_owned",
                "insert",
                "r2",
                full("r2"),
                seq=2,
                at=11,
                origin=stranger,
                tenant="t1",
            ),
        ],
    )
    assert (result.applied, result.quarantined) == (0, 2)
    assert {key: row["reason"] for key, row in quarantine(app).items()} == {
        (stranger, 1): "unknown_origin",
        (stranger, 2): "unknown_origin",
    }
    assert table_rows(app, ApplyOwned) == {}
    assert meta(app, CHANGES_TABLE) == []
    certify(app, stranger, tenant=None)
    retried = retry_quarantine(app.network)
    assert (retried.applied, retried.quarantined) == (2, 0)
    assert set(table_rows(app, ApplyOwned)) == {"r1", "r2"}


def test_a_tenant_change_from_an_origin_without_certificate_waits(app) -> None:
    gossip_node(app, A, permissions=("client",))
    result = apply_batch(
        app.network,
        [
            change(
                app,
                "apply_tenanted",
                "insert",
                "r1",
                full("r1", tenant_id="t1"),
                seq=1,
                at=10,
                tenant="t1",
            )
        ],
    )
    assert (result.applied, result.quarantined) == (0, 1)
    assert quarantine(app)[(A, 1)]["reason"] == "unknown_origin"
    certify(app, A, tenant="t1")
    retried = retry_quarantine(app.network)
    assert (retried.applied, retried.quarantined) == (1, 0)
    assert set(table_rows(app, ApplyTenanted)) == {"r1"}


def test_a_certificate_of_another_network_does_not_vouch_for_the_origin(app) -> None:
    app.network.network_id = public_id(hashlib.sha256(b"other-network").digest())
    certify(app, A, tenant="t1")
    result = apply_batch(
        app.network,
        [change(app, "apply_owned", "insert", "r1", full("r1"), seq=1, at=10, tenant="t1")],
    )
    assert (result.applied, result.quarantined) == (0, 1)
    assert quarantine(app)[(A, 1)]["reason"] == "unknown_origin"


def tenant_row(app, pk: str):
    return table_rows(app, ApplyTenanted).get(pk)


def test_a_tenant_node_cannot_update_a_row_of_another_tenant_with_a_null_label(app) -> None:
    certify(app, A, tenant="t1")
    apply_batch(
        app.network,
        [
            change(
                app,
                "apply_tenanted",
                "insert",
                "r1",
                full("r1", tenant_id="t1", title="mine"),
                seq=1,
                at=10,
                tenant="t1",
            )
        ],
    )
    result = apply_batch(
        app.network,
        [
            change(
                app,
                "apply_tenanted",
                "update",
                "r1",
                {"title": "stolen"},
                seq=2,
                at=20,
                tenant=None,
            )
        ],
    )
    assert (result.applied, result.quarantined) == (1, 0)
    assert tenant_row(app, "r1")["title"] == "mine"
    assert [row["origin_seq"] for row in meta(app, CHANGES_TABLE)] == [1, 2]


def test_a_tenant_node_cannot_insert_a_row_with_another_tenant_column(app) -> None:
    certify(app, A, tenant="t1")
    apply_batch(
        app.network,
        [
            change(
                app,
                "apply_tenanted",
                "insert",
                "r1",
                full("r1", tenant_id="t2"),
                seq=1,
                at=10,
                tenant="t1",
            )
        ],
    )
    assert tenant_row(app, "r1") is None
    assert [row["origin_seq"] for row in meta(app, CHANGES_TABLE)] == [1]


def test_a_tenant_node_cannot_delete_a_row_of_another_tenant(app) -> None:
    apply_batch(
        app.network,
        [
            change(
                app,
                "apply_tenanted",
                "insert",
                "r1",
                full("r1", tenant_id="t2"),
                seq=1,
                at=10,
                tenant="t2",
            )
        ],
    )
    certify(app, A, tenant="t1")
    apply_batch(
        app.network,
        [change(app, "apply_tenanted", "delete", "r1", {}, seq=2, at=20, tenant="t1")],
    )
    assert tenant_row(app, "r1")["tenant_id"] == "t2"
    assert [row["origin_seq"] for row in meta(app, CHANGES_TABLE)] == [1, 2]


def test_a_tenant_node_cannot_write_a_table_without_a_tenant_column(app) -> None:
    certify(app, A, tenant="t1")
    apply_batch(
        app.network,
        [change(app, "apply_shared", "insert", "r1", full("r1"), seq=1, at=10, tenant="t1")],
    )
    assert table_rows(app, ApplyShared) == {}
    assert [row["origin_seq"] for row in meta(app, CHANGES_TABLE)] == [1]


def test_a_file_row_of_another_tenant_is_refused(app) -> None:
    from stackemic.mesh.schema import FILES_TABLE
    from stackemic.runtime.network.replication.apply import _Change, _origin_may_write
    from stackemic.runtime.network.replication.plan import ReplicatedTable, table_fingerprint

    entry = ReplicatedTable(
        name=FILES_TABLE.name,
        policy="multi_writer",
        table=FILES_TABLE,
        model=None,
        tenant_column="tenant",
        fingerprint=table_fingerprint(FILES_TABLE),
    )
    certificate = issue_certificate(
        network_seed=NETWORK_SEED,
        node=A,
        application="apply",
        permissions=("runner",),
        tenant="t1",
        ttl_seconds=3600.0,
        now=time.time(),
    )

    def file_row(tenant: str | None) -> _Change:
        return _Change(
            A, clock(10), tenant, FILES_TABLE.name, "f1", "insert", {}, entry.fingerprint, 1
        )

    with app.database_runtime.engine.connect() as connection:
        assert not _origin_may_write(
            connection, certificate, entry, file_row("t2"), {"tenant": "t2"}
        )
        assert _origin_may_write(connection, certificate, entry, file_row("t1"), {"tenant": "t1"})


def test_an_untenanted_origin_cannot_move_a_row_between_tenants(app) -> None:
    apply_batch(
        app.network,
        [
            change(
                app,
                "apply_tenanted",
                "insert",
                "r1",
                full("r1", tenant_id="t1", title="mine"),
                seq=1,
                at=10,
                origin=C,
                tenant="t1",
            )
        ],
    )
    result = apply_batch(
        app.network,
        [
            change(
                app,
                "apply_tenanted",
                "update",
                "r1",
                {"tenant_id": "t2", "title": "moved"},
                seq=2,
                at=20,
                origin=B,
                tenant="t2",
            )
        ],
    )
    assert (result.applied, result.quarantined) == (1, 0)
    assert tenant_row(app, "r1")["tenant_id"] == "t1"
    assert tenant_row(app, "r1")["title"] == "mine"


def test_a_change_of_a_client_origin_to_a_data_table_is_neither_stored_nor_applied(app) -> None:
    # The change stays out of the log: when the data roles of the node change, the plan digest
    # changes, the cursors start again, and the node reads the change again.
    certify(app, A, tenant=None, permissions=("client",))
    result = apply_batch(
        app.network,
        [change(app, "apply_owned", "insert", "r1", full("r1"), seq=1, at=10)],
    )
    assert (result.applied, result.quarantined) == (0, 0)
    assert table_rows(app, ApplyOwned) == {}
    assert meta(app, CHANGES_TABLE) == []


def test_a_remote_insert_never_overwrites_an_untracked_local_row(app) -> None:
    for model in (ApplyOwned, ApplyShared):
        with applying(), app.database_runtime.engine.begin() as connection:
            connection.execute(
                sqlite_insert(model.__table__).values(
                    id="r1",
                    title="local",
                    created_at=datetime(2026, 1, 1),
                    updated_at=datetime(2026, 1, 1),
                )
            )
    apply_batch(
        app.network,
        [
            change(app, "apply_owned", "insert", "r1", full("r1", title="remote"), seq=1, at=10),
            change(app, "apply_shared", "insert", "r1", full("r1", title="remote"), seq=2, at=10),
        ],
    )
    assert table_rows(app, ApplyOwned)["r1"]["title"] == "local"
    assert table_rows(app, ApplyShared)["r1"]["title"] == "local"
    assert meta(app, REPLICA_ROWS_TABLE) == []


def revoke_origin(app, node: str, *, at: int, issued_before: float | None = None) -> None:
    """Store a revocation of ``node`` that the admin made ``at`` milliseconds after the base."""

    with applying(), app.database_runtime.engine.begin() as connection:
        connection.execute(
            NETWORK_REVOCATIONS_TABLE.insert().values(
                id=f"rv-{node[:6]}-{at}",
                node_id=node,
                issued_before=issued_before,
                reason="test",
                revoked_at=(BASE_MS + at) / 1000,
            )
        )


def test_the_order_of_a_revocation_and_a_change_does_not_change_the_result(tmp_path) -> None:
    """Revocation stops sessions and renewals, not signed changes: both orders give one state."""

    first, second = make_app(tmp_path, "revoke-first"), make_app(tmp_path, "change-first")
    try:
        for app in (first, second):
            know_admin(app)
        revoked = revocation(first, "insert", "rv1", seq=1, origin=ADMIN, node=A)
        late = change(first, "apply_owned", "insert", "row", full("row"), seq=1, at=9000)
        backdated = change(first, "apply_owned", "insert", "old", full("old"), seq=2, at=-5000)
        apply_batch(first.network, [revoked])
        apply_batch(first.network, [late, backdated])
        apply_batch(second.network, [late, backdated])
        apply_batch(second.network, [revoked])
        assert set(table_rows(first, ApplyOwned)) == {"row", "old"}
        assert table_rows(first, ApplyOwned) == table_rows(second, ApplyOwned)
        assert revocation_rows(first) == revocation_rows(second)
        assert meta(first, REPLICA_ROWS_TABLE) == meta(second, REPLICA_ROWS_TABLE)
        # The log order is the order of arrival; the set of changes is the same.
        assert sorted(
            (row["origin_node"], row["origin_seq"]) for row in meta(first, CHANGES_TABLE)
        ) == sorted((row["origin_node"], row["origin_seq"]) for row in meta(second, CHANGES_TABLE))
        for app in (first, second):
            nodes, _ = app.network.revocations()
            assert A in nodes
    finally:
        first.database_runtime.engine.dispose()
        second.database_runtime.engine.dispose()


def test_a_change_of_a_superseded_certificate_is_applied(app) -> None:
    certificate = issue_certificate(
        network_seed=NETWORK_SEED,
        node=C,
        application="apply",
        permissions=("runner",),
        tenant=None,
        ttl_seconds=3600.0,
        now=time.time(),
    )
    gossip_node(app, C, permissions=("client",), certificate=certificate.to_json())
    revoke_origin(app, C, at=5000, issued_before=certificate.issued_at + 60)
    result = apply_batch(
        app.network,
        [change(app, "apply_owned", "insert", "new", full("new"), seq=1, at=9000, origin=C)],
    )
    assert (result.applied, result.quarantined) == (1, 0)
    assert set(table_rows(app, ApplyOwned)) == {"new"}


def test_revoking_the_admin_origin_still_applies_its_earlier_revocation(app) -> None:
    know_admin(app)
    revoke_origin(app, ADMIN, at=5000)
    result = apply_batch(app.network, [revocation(app, "insert", "rv1", seq=1, origin=ADMIN)])
    assert result.applied == 1
    assert len(revocation_rows(app)) == 2


def test_a_delete_of_an_unseen_row_records_a_tombstone_without_owner(app) -> None:
    result = apply_batch(
        app.network, [change(app, "apply_owned", "delete", "r1", {}, seq=9, at=30)]
    )
    assert result.applied == 1
    (replica,) = meta(app, REPLICA_ROWS_TABLE)
    assert (replica["primary_key"], replica["owner_node"], replica["deleted"]) == ("r1", None, True)
    assert replica["hlc"] == clock(30, node=A)


def owner_state(app):
    """Rows, replica records and quarantine keys: what two converged nodes must share."""

    return (
        table_rows(app, ApplyOwned),
        [
            (row["primary_key"], row["owner_node"], row["hlc"], row["deleted"])
            for row in meta(app, REPLICA_ROWS_TABLE)
        ],
        sorted(quarantine(app)),
    )


def settle_in_order(app, items):
    for item in items:
        apply_batch(app.network, [item])
    for _ in range(3):
        retry_quarantine(app.network)
    return owner_state(app)


def converged_in_both_orders(tmp_path, items_for):
    first, second = make_app(tmp_path, "first"), make_app(tmp_path, "second")
    try:
        forward = settle_in_order(first, items_for(first))
        backward = settle_in_order(second, list(reversed(items_for(second))))
    finally:
        first.database_runtime.engine.dispose()
        second.database_runtime.engine.dispose()
    assert forward == backward
    return forward


def test_a_forged_delete_cannot_block_the_insert_of_the_owner(tmp_path) -> None:
    rows, replica, held = converged_in_both_orders(
        tmp_path,
        lambda app: [
            change(
                app, "apply_owned", "insert", "r1", full("r1", title="x"), seq=1, at=10, origin=A
            ),
            change(app, "apply_owned", "delete", "r1", {}, seq=1, at=20, origin=B),
        ],
    )
    assert rows["r1"]["title"] == "x"
    assert replica == [("r1", A, clock(10, node=A), False)]
    assert held == []


def test_a_forged_update_cannot_block_or_change_the_row_of_the_owner(tmp_path) -> None:
    rows, replica, held = converged_in_both_orders(
        tmp_path,
        lambda app: [
            change(
                app, "apply_owned", "insert", "r1", full("r1", title="x"), seq=1, at=10, origin=A
            ),
            change(app, "apply_owned", "update", "r1", {"title": "forged"}, seq=1, at=20, origin=B),
        ],
    )
    assert rows["r1"]["title"] == "x"
    assert replica == [("r1", A, clock(10, node=A), False)]
    assert held == []


def test_an_update_of_the_owner_that_arrives_before_its_insert_is_applied_after_it(
    tmp_path,
) -> None:
    rows, replica, held = converged_in_both_orders(
        tmp_path,
        lambda app: [
            change(app, "apply_owned", "insert", "r1", full("r1", title="x"), seq=1, at=10),
            change(app, "apply_owned", "update", "r1", {"title": "y"}, seq=2, at=20),
        ],
    )
    assert rows["r1"]["title"] == "y"
    assert replica == [("r1", A, clock(10, node=A), False)]
    assert held == []


def test_an_older_delete_of_the_inserting_origin_leaves_the_row_alive(tmp_path) -> None:
    rows, replica, _ = converged_in_both_orders(
        tmp_path,
        lambda app: [
            change(app, "apply_owned", "delete", "r1", {}, seq=1, at=10),
            change(app, "apply_owned", "insert", "r1", full("r1", title="x"), seq=2, at=20),
        ],
    )
    assert rows["r1"]["title"] == "x"
    assert replica == [("r1", A, clock(20, node=A), False)]


def test_a_newer_delete_of_the_inserting_origin_keeps_the_row_deleted(tmp_path) -> None:
    rows, replica, _ = converged_in_both_orders(
        tmp_path,
        lambda app: [
            change(app, "apply_owned", "insert", "r1", full("r1", title="x"), seq=1, at=10),
            change(app, "apply_owned", "delete", "r1", {}, seq=2, at=20),
        ],
    )
    assert rows == {}
    assert replica == [("r1", A, clock(20, node=A), True)]


def test_forged_deletes_cannot_hide_the_own_delete_of_the_inserting_origin(tmp_path) -> None:
    rows, replica, held = converged_in_both_orders(
        tmp_path,
        lambda app: [
            change(app, "apply_owned", "insert", "r1", full("r1", title="x"), seq=1, at=10),
            change(app, "apply_owned", "delete", "r1", {}, seq=2, at=20),
            change(app, "apply_owned", "delete", "r1", {}, seq=1, at=30, origin=B),
            change(app, "apply_owned", "delete", "r1", {}, seq=1, at=15, origin=C),
        ],
    )
    assert rows == {}
    assert replica == [("r1", A, clock(20, node=A), True)]
    assert held == []


def test_a_newer_insert_of_the_owner_after_its_delete_resurrects_in_every_order(tmp_path) -> None:
    rows, replica, _ = converged_in_both_orders(
        tmp_path,
        lambda app: [
            change(app, "apply_owned", "insert", "r1", full("r1", title="life0"), seq=1, at=10),
            change(app, "apply_owned", "delete", "r1", {}, seq=2, at=20),
            change(app, "apply_owned", "insert", "r1", full("r1", title="life1"), seq=3, at=30),
            change(app, "apply_owned", "delete", "r1", {}, seq=1, at=25, origin=B),
        ],
    )
    assert rows["r1"]["title"] == "life1"
    assert replica == [("r1", A, clock(30, node=A), False)]


def test_owner_delete_never_removes_an_untracked_local_row(app) -> None:
    with app.database_runtime.engine.begin() as connection, applying():
        connection.execute(
            ApplyOwned.__table__.insert().values(
                id="r1",
                created_at=datetime(2026, 1, 1),
                updated_at=datetime(2026, 1, 1),
                title="local",
                body="",
            )
        )
    apply_batch(app.network, [change(app, "apply_owned", "delete", "r1", {}, seq=1, at=30)])
    assert set(table_rows(app, ApplyOwned)) == {"r1"}
    assert meta(app, REPLICA_ROWS_TABLE) == []


def test_a_tenant_node_drops_changes_of_other_tenants_that_a_peer_sends(app) -> None:
    app.network.certificate = issue_certificate(
        network_seed=NETWORK_SEED,
        node=app.network.node_id,
        application=app.network.application,
        permissions=("client",),
        tenant="t1",
        ttl_seconds=3600.0,
        now=time.time(),
    )
    certify(app, A, tenant=None)
    result = apply_batch(
        app.network,
        [
            change(app, "apply_owned", "insert", "r1", full("r1"), seq=1, at=10, tenant="t2"),
            change(app, "apply_owned", "insert", "r2", full("r2"), seq=2, at=11, tenant="t1"),
            change(app, "apply_owned", "insert", "r3", full("r3"), seq=3, at=12, tenant=None),
        ],
    )
    assert (result.applied, result.quarantined) == (2, 0)
    assert set(table_rows(app, ApplyOwned)) == {"r2", "r3"}
    assert [row["origin_seq"] for row in meta(app, CHANGES_TABLE)] == [2, 3]


def test_an_old_owner_update_and_a_newer_one_in_any_order_keep_the_newest_value(tmp_path) -> None:
    rows, replica, held = converged_in_both_orders(
        tmp_path,
        lambda app: [
            change(
                app, "apply_owned", "insert", "r1", full("r1", title="t0", body="b0"), seq=1, at=10
            ),
            change(app, "apply_owned", "update", "r1", {"title": "t1"}, seq=2, at=20),
            change(app, "apply_owned", "update", "r1", {"body": "b2"}, seq=3, at=30),
            change(app, "apply_owned", "update", "r1", {"title": "t3"}, seq=4, at=40),
        ],
    )
    assert (rows["r1"]["title"], rows["r1"]["body"]) == ("t3", "b2")
    assert replica == [("r1", A, clock(10, node=A), False)]
    assert held == []


def test_an_insert_over_a_deleted_row_by_another_origin_applies_in_every_order(tmp_path) -> None:
    first, second = make_app(tmp_path, "first"), make_app(tmp_path, "second")
    try:
        items = lambda app: [  # noqa: E731
            change(app, "apply_owned", "insert", "r1", full("r1", title="a"), seq=1, at=10),
            change(app, "apply_owned", "delete", "r1", {}, seq=2, at=20),
            change(
                app, "apply_owned", "insert", "r1", full("r1", title="b"), seq=1, at=30, origin=B
            ),
        ]
        forward = settle_in_order(first, items(first))
        # Only the delete of A remains after compaction on another node, so A is not the owner there.
        late = settle_in_order(second, [items(second)[1], items(second)[2]])
    finally:
        first.database_runtime.engine.dispose()
        second.database_runtime.engine.dispose()
    assert forward[:2] == late[:2]
    assert forward[0]["r1"]["title"] == "b"
    assert forward[1] == [("r1", B, clock(30, node=B), False)]


@pytest.mark.parametrize("policy_table", ["apply_owned", "apply_shared"])
def test_a_compacted_change_that_arrives_again_changes_nothing(tmp_path, policy_table) -> None:
    app = make_app(tmp_path)
    try:
        items = [
            change(
                app, policy_table, "insert", "r1", full("r1", title="t0", body="b0"), seq=1, at=10
            ),
            change(app, policy_table, "update", "r1", {"title": "t1"}, seq=2, at=20),
            change(app, policy_table, "update", "r1", {"title": "t2", "body": "b2"}, seq=3, at=30),
            change(app, policy_table, "insert", "r2", full("r2", title="x"), seq=4, at=35),
            change(app, policy_table, "delete", "r2", {}, seq=5, at=40),
        ]
        apply_batch(app.network, items)
        model = ApplyOwned if policy_table == "apply_owned" else ApplyShared
        before = (
            table_rows(app, model),
            [dict(row) for row in meta(app, REPLICA_ROWS_TABLE)],
            [dict(row) for row in meta(app, REPLICA_COLUMNS_TABLE)],
        )
        removed = sync.compact(app.network, now=time.time() + 10 * 24 * 3600)
        assert removed > 0
        assert apply_batch(app.network, items).quarantined == 0
        after = (
            table_rows(app, model),
            [dict(row) for row in meta(app, REPLICA_ROWS_TABLE)],
            [dict(row) for row in meta(app, REPLICA_COLUMNS_TABLE)],
        )
    finally:
        app.database_runtime.engine.dispose()
    assert after == before
    assert before[0]["r1"]["title"] == "t2" and "r2" not in before[0]


@pytest.mark.parametrize("policy_table", ["apply_owned", "apply_shared"])
def test_a_compacted_change_that_arrives_again_is_not_stored_again(tmp_path, policy_table) -> None:
    # A stored change gets a new log position, so every peer reads it again. Nodes that compact at
    # different times would pass their old changes around without end.
    app = make_app(tmp_path)
    old = -10 * 24 * 3600 * 1000
    try:
        items = [
            change(app, policy_table, "insert", "r1", full("r1", title="t0"), seq=1, at=old + 10),
            change(app, policy_table, "update", "r1", {"title": "t1"}, seq=2, at=old + 20),
            change(app, policy_table, "update", "r1", {"title": "t2"}, seq=3, at=old + 30),
        ]
        apply_batch(app.network, items)
        sync.compact(app.network, now=time.time() + 10 * 24 * 3600)
        before = [dict(row) for row in meta(app, CHANGES_TABLE)]
        assert [row["origin_seq"] for row in before] == [1, 3]
        apply_batch(app.network, items)
        after = [dict(row) for row in meta(app, CHANGES_TABLE)]
    finally:
        app.database_runtime.engine.dispose()
    assert after == before


def test_a_replaced_change_within_the_retention_time_is_stored(app) -> None:
    items = [
        change(app, "apply_shared", "insert", "r1", full("r1", title="t0"), seq=1, at=0),
        change(app, "apply_shared", "update", "r1", {"title": "t2"}, seq=3, at=2),
        change(app, "apply_shared", "update", "r1", {"title": "t1"}, seq=2, at=1),
    ]
    for item in items:
        apply_batch(app.network, [item])
    assert {row["origin_seq"] for row in meta(app, CHANGES_TABLE)} == {1, 2, 3}


def test_an_old_update_that_arrives_before_the_insert_of_its_new_owner_is_kept(app) -> None:
    old = -10 * 24 * 3600 * 1000

    def owned(op, columns, seq, at, origin):
        return change(app, "apply_owned", op, "k", columns, seq=seq, at=old + at, origin=origin)

    items = [
        owned("insert", full("k", title="a"), 1, 10, A),
        owned("update", {"title": "b2"}, 2, 40, B),
        owned("delete", {}, 2, 20, A),
        owned("insert", full("k", title="b"), 1, 30, B),
    ]
    for item in items:
        apply_batch(app.network, [item])
    assert table_rows(app, ApplyOwned)["k"]["title"] == "b2"


PLAN = "plan-digest-1"


def stored_cursor(app, peer: str):
    with app.database_runtime.engine.connect() as connection:
        row = connection.execute(
            select(REPLICA_CURSORS_TABLE).where(REPLICA_CURSORS_TABLE.c.peer_node == peer)
        ).first()
    return None if row is None else (row.epoch, row.after_position, row.tenant)


def test_the_cursor_is_stored_with_the_batch(app) -> None:
    insert = change(app, "apply_owned", "insert", "r1", full("r1"), seq=1, at=10)
    assert (
        apply_batch(app.network, [insert], cursor=Cursor(B, "bulk", "e1", 9, None, PLAN)).applied
        == 1
    )
    assert stored_cursor(app, B) == ("e1", 9, None)
    assert load_cursor(
        app.network.app.database_runtime.engine.connect(), B, "bulk", None, PLAN
    ) == Cursor(B, "bulk", "e1", 9, None, PLAN)


def test_a_cursor_alone_moves_for_an_empty_batch(app) -> None:
    apply_batch(app.network, [], cursor=Cursor(B, "bulk", "e1", 5, None, PLAN))
    apply_batch(app.network, [], cursor=Cursor(B, "bulk", "e1", 12, None, PLAN))
    assert stored_cursor(app, B) == ("e1", 12, None)


def test_the_cursor_moves_past_quarantined_and_failing_changes(app) -> None:
    unknown = change(app, "apply_owned", "insert", "r1", full("r1"), seq=1, at=10, fingerprint="x")
    good = change(app, "apply_owned", "insert", "r2", full("r2"), seq=2, at=11)
    result = apply_batch(
        app.network, [unknown, good], cursor=Cursor(B, "bulk", "e1", 7, None, PLAN)
    )
    assert (result.applied, result.quarantined) == (1, 1)
    assert stored_cursor(app, B) == ("e1", 7, None)
    assert set(quarantine(app)) == {(A, 1)}


def test_the_cursor_moves_after_the_per_change_fallback(app, monkeypatch) -> None:
    from sqlalchemy.exc import IntegrityError

    insert = change(app, "apply_owned", "insert", "r1", full("r1"), seq=1, at=10)
    calls = {"count": 0}
    real = apply_module._apply

    def failing_once(runtime, changes, cursor, now, live_groups):
        calls["count"] += 1
        if calls["count"] == 1:
            raise IntegrityError("insert", {}, Exception("boom"))
        return real(runtime, changes, cursor, now, live_groups)

    monkeypatch.setattr(apply_module, "_apply", failing_once)
    result = apply_batch(app.network, [insert], cursor=Cursor(B, "bulk", "e1", 3, None, PLAN))
    assert result.applied == 1
    assert stored_cursor(app, B) == ("e1", 3, None)


def test_the_per_change_fallback_keeps_the_sequence_order_of_each_origin(app, monkeypatch) -> None:
    """A peer log can hold the update of a row before its insert; the fallback must not wait."""

    from sqlalchemy.exc import IntegrityError

    insert = change(app, "apply_owned", "insert", "r1", full("r1", title="one"), seq=1, at=10)
    update = change(app, "apply_owned", "update", "r1", {"title": "two"}, seq=2, at=20)
    real = apply_module._apply

    def whole_batch_fails(runtime, changes, cursor, now, live_groups):
        if len(changes) > 1:
            raise IntegrityError("insert", {}, Exception("boom"))
        return real(runtime, changes, cursor, now, live_groups)

    monkeypatch.setattr(apply_module, "_apply", whole_batch_fails)
    result = apply_batch(app.network, [update, insert])
    assert (result.applied, result.quarantined) == (2, 0)
    assert table_rows(app, ApplyOwned)["r1"]["title"] == "two"
    assert quarantine(app) == {}


def test_a_failed_batch_moves_neither_the_cursor_nor_the_rows(app, monkeypatch) -> None:
    insert = change(app, "apply_owned", "insert", "r1", full("r1"), seq=1, at=10)

    def broken(session, node_id, clock):
        raise RuntimeError("the node stops before the commit")

    monkeypatch.setattr(apply_module, "_store_clock", broken)
    with pytest.raises(RuntimeError):
        apply_batch(app.network, [insert], cursor=Cursor(B, "bulk", "e1", 3, None, PLAN))
    assert stored_cursor(app, B) is None
    assert table_rows(app, ApplyOwned) == {}
    assert meta(app, CHANGES_TABLE) == []


def test_an_applied_change_gets_the_next_log_position(app) -> None:
    items = [
        change(app, "apply_owned", "insert", "r1", full("r1"), seq=1, at=10),
        change(app, "apply_owned", "update", "r1", {"title": "x"}, seq=2, at=20),
        change(app, "apply_owned", "insert", "r2", full("r2"), seq=3, at=15),
    ]
    apply_batch(app.network, items)
    stored = meta(app, CHANGES_TABLE)
    assert [row["origin_seq"] for row in stored] == [1, 2, 3]
    assert [row["log_position"] for row in stored] == sorted(row["log_position"] for row in stored)
    assert len({row["log_position"] for row in stored}) == 3


def test_a_cursor_starts_again_when_the_tenant_of_the_node_changes(app) -> None:
    apply_batch(app.network, [], cursor=Cursor(B, "bulk", "e1", 30, "t1", PLAN))
    with app.database_runtime.engine.connect() as connection:
        assert load_cursor(connection, B, "bulk", "t1", PLAN) == Cursor(
            B, "bulk", "e1", 30, "t1", PLAN
        )
        # The rows of other tenants were skipped under the old tenant: read the log again.
        assert load_cursor(connection, B, "bulk", "t2", PLAN) == Cursor(
            B, "bulk", None, 0, "t2", PLAN
        )
        assert load_cursor(connection, B, "bulk", None, PLAN) == Cursor(
            B, "bulk", None, 0, None, PLAN
        )
        assert load_cursor(connection, C, "bulk", None, PLAN) == Cursor(
            C, "bulk", None, 0, None, PLAN
        )


def test_a_log_position_is_never_reused_after_compaction(app) -> None:
    apply_batch(
        app.network,
        [
            change(app, "apply_owned", "insert", "r1", full("r1", title="a"), seq=1, at=10),
            change(app, "apply_owned", "update", "r1", {"title": "b"}, seq=2, at=30),
        ],
    )
    # A late copy of an older update is redundant and gets the highest position.
    apply_batch(
        app.network, [change(app, "apply_owned", "update", "r1", {"title": "a2"}, seq=3, at=20)]
    )
    highest = max(row["log_position"] for row in meta(app, CHANGES_TABLE))
    assert sync.compact(app.network, now=time.time() + 10 * 24 * 3600) == 1  # seq 3
    apply_batch(app.network, [change(app, "apply_owned", "insert", "r2", full("r2"), seq=4, at=40)])
    newest = max(row["log_position"] for row in meta(app, CHANGES_TABLE))
    assert newest > highest


# ------------------------------------------------- compaction keeps what a late node needs

LONG_AFTER = 10 * 24 * 3600


def served_log(app) -> list[dict[str, Any]]:
    """The signed changes that ``app`` serves to a peer that reads its log from the start."""

    with app.database_runtime.engine.connect() as connection:
        wire, _, _ = sync.serve_pull(
            connection,
            plan=app.network.replication_plan,
            lane="bulk",
            after=0,
            tenant=None,
            limit=10_000,
        )
    return wire


def served_keys(app) -> set[tuple[str, int]]:
    return {(item["origin_node"], item["origin_seq"]) for item in served_log(app)}


def history_with_resurrection(app) -> dict[str, dict[str, Any]]:
    """The row ``k`` is inserted by A, deleted by A, and inserted again by B."""

    return {
        "a_insert": change(app, "apply_owned", "insert", "k", full("k", title="x"), seq=1, at=10),
        "a_update": change(app, "apply_owned", "update", "k", {"title": "x2"}, seq=2, at=15),
        "a_delete": change(app, "apply_owned", "delete", "k", {}, seq=3, at=20),
        "b_insert": change(
            app, "apply_owned", "insert", "k", full("k", title="y"), seq=1, at=30, origin=B
        ),
    }


def late_node_settles(tmp_path, name: str, held, served, *, reverse: bool):
    """A node that holds ``held`` reads ``served`` one change at a time, in either order."""

    late = make_app(tmp_path, name)
    try:
        apply_batch(late.network, held(late))
        items = served(late)
        return settle_in_order(late, list(reversed(items)) if reverse else items)
    finally:
        late.database_runtime.engine.dispose()


@pytest.mark.parametrize("reverse", [False, True], ids=["delete-first", "insert-first"])
def test_a_node_that_missed_the_delete_of_the_former_owner_converges_after_compaction(
    tmp_path, reverse
) -> None:
    peer = make_app(tmp_path, "peer")
    try:
        log = history_with_resurrection(peer)
        apply_batch(peer.network, list(log.values()))
        assert sync.compact(peer.network, now=time.time() + LONG_AFTER) > 0
        # The delete of A is not a change of the owner B, but a node that holds only the insert
        # of A needs it; the insert and the update of A are not needed.
        assert served_keys(peer) == {(A, 3), (B, 1)}
        expected = owner_state(peer)
        assert expected[1] == [("k", B, clock(30, node=B), False)]
        assert expected[0]["k"]["title"] == "y"
        settled = late_node_settles(
            tmp_path,
            "late",
            lambda late: [log["a_insert"]],
            lambda late: served_log(peer),
            reverse=reverse,
        )
    finally:
        peer.database_runtime.engine.dispose()
    assert settled == expected


def test_a_node_that_never_saw_the_former_owner_converges_after_compaction(tmp_path) -> None:
    peer = make_app(tmp_path, "peer")
    try:
        log = history_with_resurrection(peer)
        apply_batch(peer.network, list(log.values()))
        sync.compact(peer.network, now=time.time() + LONG_AFTER)
        expected = owner_state(peer)
        for reverse in (False, True):
            assert (
                late_node_settles(
                    tmp_path,
                    f"fresh-{reverse}",
                    lambda late: [],
                    lambda late: served_log(peer),
                    reverse=reverse,
                )
                == expected
            )
    finally:
        peer.database_runtime.engine.dispose()


def test_compaction_after_a_resurrection_is_idempotent(tmp_path) -> None:
    peer = make_app(tmp_path, "peer")
    try:
        apply_batch(peer.network, list(history_with_resurrection(peer).values()))
        later = time.time() + LONG_AFTER
        assert sync.compact(peer.network, now=later) == 2
        assert sync.compact(peer.network, now=later) == 0
        assert served_keys(peer) == {(A, 3), (B, 1)}
    finally:
        peer.database_runtime.engine.dispose()


def chain(app) -> dict[str, dict[str, Any]]:
    """A inserts and deletes ``k``, B inserts, updates and deletes it, C inserts and updates it."""

    def owned(op, columns, seq, at, origin):
        return change(app, "apply_owned", op, "k", columns, seq=seq, at=at, origin=origin)

    return {
        "a_insert": owned("insert", full("k", title="a"), 1, 10, A),
        "a_delete": owned("delete", {}, 2, 20, A),
        "b_insert": owned("insert", full("k", title="b"), 1, 30, B),
        "b_update": owned("update", {"title": "b2"}, 2, 35, B),
        "b_delete": owned("delete", {}, 3, 40, B),
        "c_insert": owned("insert", full("k", title="c"), 1, 50, C),
        "c_update": owned("update", {"title": "c2"}, 2, 60, C),
    }


@pytest.mark.parametrize("reverse", [False, True], ids=["forward", "reverse"])
@pytest.mark.parametrize(
    "held", [[], ["a_insert"], ["a_insert", "a_delete", "b_insert"]], ids=["fresh", "at-a", "at-b"]
)
def test_a_chain_of_owners_converges_on_a_late_node_after_compaction(
    tmp_path, held, reverse
) -> None:
    peer = make_app(tmp_path, "peer")
    try:
        log = chain(peer)
        apply_batch(peer.network, list(log.values()))
        sync.compact(peer.network, now=time.time() + LONG_AFTER)
        # The owner C keeps its insert and its newest update; A and B keep their newest delete.
        assert served_keys(peer) == {(A, 2), (B, 3), (C, 1), (C, 2)}
        expected = owner_state(peer)
        assert expected[0]["k"]["title"] == "c2"
        settled = late_node_settles(
            tmp_path,
            "late",
            lambda late: [chain(late)[name] for name in held],
            lambda late: served_log(peer),
            reverse=reverse,
        )
    finally:
        peer.database_runtime.engine.dispose()
    assert settled == expected


@pytest.mark.parametrize("reverse", [False, True], ids=["forward", "reverse"])
def test_a_chain_of_owners_converges_in_any_order_when_nothing_is_compacted(
    tmp_path, reverse
) -> None:
    peer = make_app(tmp_path, "peer")
    try:
        log = chain(peer)
        apply_batch(peer.network, list(log.values()))
        expected = owner_state(peer)
        settled = late_node_settles(
            tmp_path,
            "late",
            lambda late: [chain(late)["a_insert"]],
            lambda late: served_log(peer),
            reverse=reverse,
        )
    finally:
        peer.database_runtime.engine.dispose()
    assert settled == expected


def test_the_changes_of_a_new_owner_that_arrive_before_its_insert_are_not_lost(tmp_path) -> None:
    """The node thinks that A owns the row, so it stores the updates and deletes of B and ignores them."""

    first, second = make_app(tmp_path, "first"), make_app(tmp_path, "second")
    try:
        log = chain(first)
        ordered = [
            log[name] for name in ("a_insert", "a_delete", "b_insert", "b_update", "b_delete")
        ]
        in_order = settle_in_order(first, ordered)
        late = chain(second)
        apply_batch(second.network, [late["a_insert"]])
        shuffled = settle_in_order(
            second, [late["b_delete"], late["b_update"], late["a_delete"], late["b_insert"]]
        )
    finally:
        first.database_runtime.engine.dispose()
        second.database_runtime.engine.dispose()
    assert in_order[0] == {}
    assert in_order[1] == [("k", B, clock(40, node=B), True)]
    assert shuffled == in_order


def test_an_insert_of_an_earlier_life_is_stored_and_ignored_when_a_newer_owner_is_alive(
    app,
) -> None:
    log = chain(app)
    apply_batch(app.network, [log["c_insert"]])
    result = apply_batch(app.network, [log["b_insert"]])
    assert (result.applied, result.quarantined) == (1, 0)
    assert table_rows(app, ApplyOwned)["k"]["title"] == "c"
    assert [(row["primary_key"], row["owner_node"]) for row in meta(app, REPLICA_ROWS_TABLE)] == [
        ("k", C)
    ]
    assert quarantine(app) == {}


def test_compaction_keeps_one_delete_for_each_other_origin_of_a_row(tmp_path) -> None:
    peer = make_app(tmp_path, "peer")
    try:
        seq = {A: 0, B: 0, C: 0}

        def step(op, columns, origin, at):
            seq[origin] += 1
            return change(
                peer, "apply_owned", op, "k", columns, seq=seq[origin], at=at, origin=origin
            )

        items = [step("insert", full("k", title="own"), A, 10)]
        for round_ in range(5):
            at = 20 + round_ * 10
            items.append(step("update", {"title": f"u{round_}"}, A, at))
            items.append(step("delete", {}, B, at + 1))
            items.append(step("delete", {}, C, at + 2))
        apply_batch(peer.network, items)
        assert sync.compact(peer.network, now=time.time() + LONG_AFTER) > 0
        kept = served_log(peer)
        deletes: dict[str, int] = {}
        for item in kept:
            if item["op"] == "delete":
                deletes[item["origin_node"]] = deletes.get(item["origin_node"], 0) + 1
        assert deletes == {B: 1, C: 1}
        assert [item["origin_seq"] for item in kept if item["origin_node"] == A] == [1, 6]
        assert table_rows(peer, ApplyOwned)["k"]["title"] == "u4"
        assert sync.compact(peer.network, now=time.time() + LONG_AFTER) == 0
    finally:
        peer.database_runtime.engine.dispose()


# --------------------------------------------- the quarantine is bounded and retried with backoff

T0 = time.time()
D = node_id("unknown-d")


def parked(app, origin: str, seq: int, key: str | None = None, *, now: float = T0) -> None:
    """Quarantine an update of a row that has no insert (``awaiting_insert``)."""

    item = change(
        app,
        "apply_owned",
        "update",
        key or f"row-{origin[:4]}-{seq}",
        {"title": "t"},
        seq=seq,
        at=seq,
        origin=origin,
    )
    result = apply_batch(app.network, [item], now=now)
    assert result.quarantined == 1


def held(app) -> dict[tuple[str, int], Any]:
    return quarantine(app)


def retried(app, *, now: float):
    """Retry the due rows and return the keys of the rows that the call touched."""

    before = {key: row["attempts"] for key, row in held(app).items()}
    retry_quarantine(app.network, now=now)
    after = held(app)
    return {key for key, row in after.items() if row["attempts"] != before.get(key)}


def test_the_wait_after_a_failed_retry_doubles_up_to_a_maximum() -> None:
    waits = [limits.delay(attempts) for attempts in range(0, 40)]
    assert waits[0] == 0
    assert waits[1] == limits.BACKOFF_BASE_SECONDS
    assert waits[2] == 2 * limits.BACKOFF_BASE_SECONDS
    assert waits[3] == 4 * limits.BACKOFF_BASE_SECONDS
    assert waits == sorted(waits)
    assert waits[-1] == limits.BACKOFF_MAX_SECONDS == 3600.0
    assert max(waits) == limits.BACKOFF_MAX_SECONDS


def test_a_row_waits_longer_after_each_failed_retry(app) -> None:
    parked(app, A, 1)
    now, previous = T0, 0.0
    for attempts in range(1, 14):
        assert retried(app, now=now) == {(A, 1)}
        row = held(app)[(A, 1)]
        assert row["attempts"] == attempts
        wait = row["next_attempt_at"] - now
        assert wait == pytest.approx(limits.delay(attempts))
        assert wait >= previous
        previous = wait
        # One second before the time, nothing is retried.
        assert retried(app, now=row["next_attempt_at"] - 1) == set()
        now = row["next_attempt_at"]
    assert previous == limits.BACKOFF_MAX_SECONDS


def test_only_the_rows_that_are_due_are_retried(app) -> None:
    parked(app, A, 1)
    parked(app, A, 2)
    assert retried(app, now=T0) == {(A, 1), (A, 2)}
    parked(app, B, 3, now=T0 + 5)
    # The rows of A wait for 10 seconds; the new row of B is due at once.
    assert retried(app, now=T0 + 5) == {(B, 3)}
    assert retried(app, now=T0 + 10) == {(A, 1), (A, 2)}


def test_a_retry_touches_at_most_the_limit_of_rows(app, monkeypatch) -> None:
    monkeypatch.setattr(limits, "RETRY_LIMIT", 5)
    monkeypatch.setattr(limits, "MAX_PER_ORIGIN", 100)
    for seq in range(1, 13):
        parked(app, A, seq)
    seen: list[int] = []
    original = apply_module.apply_batch
    monkeypatch.setattr(
        apply_module,
        "apply_batch",
        lambda runtime, changes, **options: (
            seen.append(len(changes)) or original(runtime, changes, **options)
        ),
    )
    assert len(retried(app, now=T0)) == 5
    assert len(retried(app, now=T0)) == 5
    assert len(retried(app, now=T0)) == 2
    assert retried(app, now=T0) == set()
    assert seen == [5, 5, 2]


def test_one_origin_cannot_starve_the_others(app, monkeypatch) -> None:
    monkeypatch.setattr(limits, "RETRY_LIMIT", 4)
    monkeypatch.setattr(limits, "MAX_PER_ORIGIN", 100)
    for seq in range(1, 31):
        parked(app, A, seq)
    parked(app, B, 1, now=T0 + 1)
    parked(app, C, 1, now=T0 + 2)
    touched = retried(app, now=T0 + 3)
    assert {(B, 1), (C, 1)} <= touched
    assert len(touched) == 4


def test_a_flood_of_updates_for_missing_rows_costs_one_limit_per_round(app, monkeypatch) -> None:
    monkeypatch.setattr(limits, "RETRY_LIMIT", 20)
    monkeypatch.setattr(limits, "MAX_PER_ORIGIN", 1000)
    flood = [
        change(app, "apply_owned", "update", f"ghost-{seq}", {"title": "t"}, seq=seq, at=seq)
        for seq in range(1, 401)
    ]
    assert apply_batch(app.network, flood, now=T0).quarantined == 400
    sizes: list[int] = []
    original = apply_module.apply_batch
    monkeypatch.setattr(
        apply_module,
        "apply_batch",
        lambda runtime, changes, **options: (
            sizes.append(len(changes)) or original(runtime, changes, **options)
        ),
    )
    for _ in range(20):
        retry_quarantine(app.network, now=T0)
    # Every round reads 20 rows; after 20 rounds each row has failed once and waits.
    assert sizes == [20] * 20
    retry_quarantine(app.network, now=T0)
    assert sizes == [20] * 20
    assert len(held(app)) == 400


def test_a_change_that_arrives_again_applies_at_once_whatever_its_wait(app) -> None:
    update = change(app, "apply_owned", "update", "r1", {"title": "later"}, seq=2, at=20)
    apply_batch(app.network, [update], now=T0)
    for step in range(4):
        retried(app, now=T0 + 10_000 * (step + 1))
    assert held(app)[(A, 2)]["next_attempt_at"] > T0 + 40_000
    insert = change(app, "apply_owned", "insert", "r1", full("r1", title="first"), seq=1, at=10)
    apply_batch(app.network, [insert], now=T0 + 40_001)
    # The same update arrives again from another peer: it applies in this call, the row is released.
    result = apply_batch(app.network, [update], now=T0 + 40_002)
    assert (result.applied, result.quarantined) == (1, 0)
    assert held(app) == {}
    assert table_rows(app, ApplyOwned)["r1"]["title"] == "later"


def test_a_change_of_the_same_row_that_applies_makes_the_waiting_rows_due(app) -> None:
    update = change(app, "apply_owned", "update", "r1", {"title": "later"}, seq=2, at=20)
    apply_batch(app.network, [update], now=T0)
    for step in range(5):
        retried(app, now=T0 + 10_000 * (step + 1))
    far = held(app)[(A, 2)]["next_attempt_at"]
    assert far > T0 + 50_000
    insert = change(app, "apply_owned", "insert", "r1", full("r1", title="first"), seq=1, at=10)
    apply_batch(app.network, [insert], now=T0 + 50_001)
    assert held(app)[(A, 2)]["next_attempt_at"] <= T0 + 50_001
    retry_quarantine(app.network, now=T0 + 50_001)
    assert held(app) == {}
    assert table_rows(app, ApplyOwned)["r1"]["title"] == "later"


def test_a_stored_certificate_makes_the_waiting_rows_of_its_origin_due(app) -> None:
    stranger = change(app, "apply_owned", "insert", "r9", full("r9"), seq=1, at=10, origin=D)
    apply_batch(app.network, [stranger], now=T0)
    assert held(app)[(D, 1)]["reason"] == "unknown_origin"
    for step in range(5):
        retried(app, now=T0 + 10_000 * (step + 1))
    assert held(app)[(D, 1)]["next_attempt_at"] > T0 + 50_000
    certificate = issue_certificate(
        network_seed=NETWORK_SEED,
        node=D,
        application="apply",
        permissions=("runner",),
        tenant=None,
        ttl_seconds=3600.0,
        now=time.time(),
    )
    with app.database_runtime.engine.begin() as connection:
        app.network.peers.store_certificate(connection, certificate)
    retry_quarantine(app.network, now=T0 + 50_001)
    assert held(app) == {}
    assert "r9" in table_rows(app, ApplyOwned)


def test_an_origin_cannot_park_more_than_the_cap(app, monkeypatch) -> None:
    monkeypatch.setattr(limits, "MAX_PER_ORIGIN", 10)
    for seq in range(1, 26):
        parked(app, A, seq)
    parked(app, B, 1)
    assert sorted(seq for origin, seq in held(app) if origin == A) == list(range(16, 26))
    assert (B, 1) in held(app)


def test_the_cap_holds_for_one_batch_and_for_the_per_change_fallback(app, monkeypatch) -> None:
    monkeypatch.setattr(limits, "MAX_PER_ORIGIN", 10)
    batch = [
        change(app, "apply_owned", "update", f"ghost-{seq}", {"title": "t"}, seq=seq, at=seq)
        for seq in range(1, 31)
    ]
    assert apply_batch(app.network, batch, now=T0).quarantined == 30
    assert sorted(seq for _, seq in held(app)) == list(range(21, 31))
    # Held changes that fail with an integrity error are held alone; the cap applies there too.
    more = [
        change(app, "apply_owned", "update", f"more-{seq}", {"title": "t"}, seq=seq, at=seq)
        for seq in range(31, 36)
    ]
    for item in more:
        apply_module._quarantine_alone(app.network, item, T0)
    assert len(held(app)) == 10


def test_origins_without_a_certificate_share_one_fair_budget(app, monkeypatch) -> None:
    """A member can sign changes with keys of its own making; none of them is a member."""

    monkeypatch.setattr(limits, "MAX_PER_ORIGIN", 10)
    monkeypatch.setattr(limits, "MAX_STRANGERS", 25)
    strangers = [node_id(f"stranger-{label}") for label in range(6)]
    for origin in strangers:
        for seq in range(1, 9):
            parked(app, origin, seq)
    honest = node_id("stranger-honest")
    parked(app, honest, 1)
    parked(app, A, 1)
    by_origin: dict[str, int] = {}
    for origin, _ in held(app):
        by_origin[origin] = by_origin.get(origin, 0) + 1
    assert sum(count for origin, count in by_origin.items() if origin != A) <= 25
    # Every origin that parks little keeps what it parked; the large ones pay.
    assert by_origin[honest] == 1
    assert by_origin[A] == 1
    assert all(by_origin[origin] >= 3 for origin in strangers)


def test_more_stranger_origins_than_the_budget_keep_the_newest_rows(app, monkeypatch) -> None:
    monkeypatch.setattr(limits, "MAX_STRANGERS", 5)
    for label in range(9):
        parked(app, node_id(f"flood-{label}"), 1, now=T0 + label)
    parked(app, A, 1, now=T0)
    kept = {origin for origin, _ in held(app)}
    assert A in kept
    assert kept - {A} == {node_id(f"flood-{label}") for label in range(4, 9)}


def test_a_row_older_than_the_age_limit_is_removed_at_the_next_retry(app, monkeypatch) -> None:
    parked(app, A, 1)
    parked(app, B, 1, now=T0 + limits.MAX_AGE_SECONDS - 10)
    retry_quarantine(app.network, now=T0 + limits.MAX_AGE_SECONDS + 1)
    assert set(held(app)) == {(B, 1)}


def test_revoking_an_origin_neither_removes_nor_refuses_its_waiting_changes(app) -> None:
    parked(app, A, 1)
    revoke_origin(app, A, at=100)
    retry_quarantine(app.network, now=T0)
    assert (A, 1) in held(app)
    update = change(app, "apply_owned", "update", "r1", {"title": "late"}, seq=3, at=30)
    insert = change(app, "apply_owned", "insert", "r1", full("r1", title="first"), seq=2, at=25)
    assert apply_batch(app.network, [insert, update], now=T0).applied == 2


def test_applying_a_batch_does_not_read_the_whole_quarantine(app, monkeypatch) -> None:
    monkeypatch.setattr(limits, "MAX_PER_ORIGIN", 1000)
    flood = [
        change(app, "apply_owned", "update", f"ghost-{seq}", {"title": "t"}, seq=seq, at=seq)
        for seq in range(1, 301)
    ]
    apply_batch(app.network, flood, now=T0)
    statements: list[str] = []
    engine = app.database_runtime.engine

    def record(connection, cursor, statement, parameters, context, executemany) -> None:
        statements.append(statement)

    event.listen(engine, "before_cursor_execute", record)
    try:
        apply_batch(
            app.network,
            [change(app, "apply_owned", "insert", "fresh", full("fresh"), seq=1000, at=10)],
            now=T0,
        )
    finally:
        event.remove(engine, "before_cursor_execute", record)
    touching = [text_ for text_ in statements if "_stackemic_replica_quarantine" in text_]
    assert touching
    assert all("WHERE" in text_ for text_ in touching)


def test_a_blocked_change_still_waits_for_the_older_change_of_its_row(app) -> None:
    insert = change(app, "apply_owned", "insert", "r1", full("r1", title="i"), seq=1, at=10)
    broken = altered(insert, schema_fingerprint="wrong")
    follow = change(app, "apply_owned", "update", "r1", {"title": "u"}, seq=2, at=20)
    apply_batch(app.network, [broken, follow], now=T0)
    assert {key: row["reason"] for key, row in held(app).items()} == {
        (A, 1): "schema_mismatch",
        (A, 2): "blocked",
    }


def test_a_parent_row_that_applies_makes_the_waiting_children_due(app) -> None:
    child = change(
        app,
        "apply_children",
        "insert",
        "c1",
        base("c1", parent_id="p1", label="child"),
        seq=1,
        at=10,
    )
    apply_batch(app.network, [child], now=T0)
    assert held(app)[(A, 1)]["reason"] == "integrity"
    for step in range(5):
        retried(app, now=T0 + 10_000 * (step + 1))
    assert held(app)[(A, 1)]["next_attempt_at"] > T0 + 50_000
    parent = change(app, "apply_parents", "insert", "p1", base("p1", label="parent"), seq=2, at=11)
    apply_batch(app.network, [parent], now=T0 + 50_001)
    retry_quarantine(app.network, now=T0 + 50_001)
    assert held(app) == {}
    assert table_rows(app, ApplyChild)["c1"]["parent_id"] == "p1"


def test_a_cursor_starts_again_when_the_replication_plan_changes(app) -> None:
    apply_batch(app.network, [], cursor=Cursor(B, "bulk", "e1", 30, None, PLAN))
    with app.database_runtime.engine.connect() as connection:
        assert load_cursor(connection, B, "bulk", None, PLAN) == Cursor(
            B, "bulk", "e1", 30, None, PLAN
        )
        # Changes that were removed from the quarantine under the old plan are in the log of the
        # peer behind the cursor: read the log again.
        assert load_cursor(connection, B, "bulk", None, "plan-digest-2") == Cursor(
            B, "bulk", None, 0, None, "plan-digest-2"
        )


# ------------------------------------------------- chains, earlier plans, and restarts


def announce(app, node: str, digest: str | None) -> None:
    """Record the replication plan that ``node`` announces, as its hello does."""

    with app.database_runtime.engine.begin() as connection:
        connection.execute(
            sqlite_insert(NETWORK_NODES_TABLE)
            .values(
                node_id=node,
                application="apply",
                permissions="[]",
                address="{}",
                replication_digest=digest,
                updated_at=time.time(),
            )
            .on_conflict_do_update(index_elements=["node_id"], set_={"replication_digest": digest})
        )


def shared_chain(app, count: int, *, fingerprint: str = "0" * 64) -> list[dict[str, Any]]:
    """An insert of ``apply_shared/r1`` under another schema, then ``count`` updates."""

    head = change(
        app,
        "apply_shared",
        "insert",
        "r1",
        full("r1", title="t0", body="from the insert"),
        seq=1,
        at=1,
        fingerprint=fingerprint,
    )
    return [head] + [
        change(app, "apply_shared", "update", "r1", {"title": f"t{seq}"}, seq=seq, at=seq)
        for seq in range(2, count + 2)
    ]


def test_a_blocked_change_is_due_with_the_change_before_it_and_counts_no_attempts(app) -> None:
    chain = shared_chain(app, 2)
    apply_batch(app.network, chain, now=T0)
    for step in range(1, 6):
        retry_quarantine(app.network, now=held(app)[(A, 1)]["next_attempt_at"])
    head = held(app)[(A, 1)]
    assert head["attempts"] == 5
    for seq in (2, 3):
        row = held(app)[(A, seq)]
        assert row["reason"] == "blocked"
        assert row["attempts"] == 0
        assert row["next_attempt_at"] == head["next_attempt_at"]


def test_a_cap_that_removes_the_head_of_a_chain_lets_the_chain_apply(app, monkeypatch) -> None:
    """One origin writes a row every second; the first change waits for ever; the cap is small."""

    monkeypatch.setattr(limits, "MAX_PER_ORIGIN", 50)
    chain = shared_chain(app, 80)
    apply_batch(app.network, chain[:41], now=T0)
    now = T0
    for _ in range(6):
        now = held(app)[(A, 1)]["next_attempt_at"]
        retry_quarantine(app.network, now=now)
    # The next changes pass the cap, which removes the oldest ones, the head among them. The
    # changes behind the head do not wait for a backoff of their own: they apply at once.
    apply_batch(app.network, chain[41:], now=now + 1)
    assert (A, 1) not in held(app)
    retry_quarantine(app.network, now=now + 1)
    assert held(app) == {}
    assert table_rows(app, ApplyShared)["r1"]["title"] == "t81"


def test_a_change_that_leaves_by_the_age_limit_makes_the_changes_behind_it_due(app) -> None:
    chain = shared_chain(app, 1)
    apply_batch(app.network, chain[:1], now=T0)
    apply_batch(app.network, chain[1:], now=T0 + limits.MAX_AGE_SECONDS - 10)
    later = T0 + limits.MAX_AGE_SECONDS + 1
    retry_quarantine(app.network, now=later)
    retry_quarantine(app.network, now=later)
    assert held(app) == {}
    assert table_rows(app, ApplyShared)["r1"]["title"] == "t2"


def test_a_change_from_an_origin_on_this_plan_under_another_schema_is_dropped(app) -> None:
    announce(app, A, app.network.replication_plan.digest)
    result = apply_batch(app.network, shared_chain(app, 1), now=T0)
    assert (result.applied, result.quarantined, result.obsolete) == (1, 0, 1)
    assert held(app) == {}
    assert table_rows(app, ApplyShared)["r1"]["title"] == "t2"


def test_a_change_from_an_origin_on_another_plan_still_waits(app) -> None:
    announce(app, A, "another-plan")
    result = apply_batch(app.network, shared_chain(app, 1), now=T0)
    assert (result.quarantined, result.obsolete) == (2, 0)
    assert held(app)[(A, 1)]["reason"] == "schema_mismatch"


def test_an_unknown_table_from_an_origin_on_this_plan_is_dropped(app) -> None:
    announce(app, A, app.network.replication_plan.digest)
    unknown = altered(
        change(app, "apply_owned", "insert", "r1", full("r1"), seq=1, at=10),
        table_name="no_such_table",
    )
    result = apply_batch(app.network, [unknown], now=T0)
    assert (result.quarantined, result.obsolete) == (0, 1)
    assert held(app) == {}


def test_waiting_changes_of_an_earlier_plan_go_once_their_origin_announces_this_plan(app) -> None:
    apply_batch(app.network, shared_chain(app, 2), now=T0)
    for _ in range(6):
        retry_quarantine(app.network, now=held(app)[(A, 1)]["next_attempt_at"])
    far = held(app)[(A, 1)]["next_attempt_at"]
    announce(app, A, app.network.replication_plan.digest)
    now = T0 + 1
    assert now < far
    retry_quarantine(app.network, now=now)
    retry_quarantine(app.network, now=now)
    assert held(app) == {}
    assert table_rows(app, ApplyShared)["r1"]["title"] == "t3"


def test_the_first_hold_of_a_change_is_reported_as_waiting(app) -> None:
    result = apply_batch(app.network, shared_chain(app, 1), now=T0)
    assert set(result.waiting) == {
        (A, "apply_shared", "schema_mismatch"),
        (A, "apply_shared", "blocked"),
    }
    again = retry_quarantine(app.network, now=T0 + 1000)
    assert again.waiting == ()


def test_a_discarded_change_leaves_the_quarantine(app) -> None:
    client = node_id("client-origin")
    item = change(app, "apply_owned", "insert", "r1", full("r1"), seq=1, at=10, origin=client)
    apply_batch(app.network, [item], now=T0)
    assert held(app)[(client, 1)]["reason"] == "unknown_origin"
    certify(app, client, tenant=None, permissions=("client",))
    retry_quarantine(app.network, now=T0 + 1000)
    assert held(app) == {}
    assert table_rows(app, ApplyOwned) == {}


def test_an_operator_discard_removes_only_the_selection_and_frees_the_chain(app) -> None:
    apply_batch(app.network, shared_chain(app, 2), now=T0)
    parked(app, B, 1)
    with app.database_runtime.engine.begin() as connection:
        listed = limits.entries(connection, limits.Selection(fingerprint="0" * 64), limit=10)
        assert [(row["origin_node"], row["origin_seq"]) for row in listed] == [(A, 1)]
        assert limits.discard(connection, limits.Selection(origin=A, fingerprint="0" * 64), T0) == 1
    assert set(held(app)) == {(A, 2), (A, 3), (B, 1)}
    assert all(held(app)[(A, seq)]["next_attempt_at"] <= T0 for seq in (2, 3))
    retry_quarantine(app.network, now=T0)
    assert set(held(app)) == {(B, 1)}
    assert table_rows(app, ApplyShared)["r1"]["title"] == "t3"


def test_the_summary_counts_the_waiting_changes_of_each_origin_by_reason(app) -> None:
    apply_batch(app.network, shared_chain(app, 2), now=T0)
    parked(app, B, 1, now=T0 + 5)
    with app.database_runtime.engine.connect() as connection:
        summary = limits.summary(connection)
    assert summary == [
        {"origin": origin, "reasons": reasons, "oldest": oldest}
        for origin, reasons, oldest in sorted(
            [
                (A, {"blocked": 2, "schema_mismatch": 1}, T0),
                (B, {"awaiting_insert": 1}, T0 + 5),
            ]
        )
    ]


def test_a_cap_that_removes_changes_of_a_member_restarts_every_cursor_once(
    app, monkeypatch
) -> None:
    monkeypatch.setattr(limits, "MAX_PER_ORIGIN", 3)
    apply_batch(app.network, [], cursor=Cursor(B, "bulk", "e1", 30, None, PLAN))
    for seq in range(1, 5):
        parked(app, A, seq, now=T0)
    assert meta(app, REPLICA_CURSORS_TABLE) == []
    assert app.network.cursors_restarted_at == T0
    apply_batch(app.network, [], cursor=Cursor(B, "bulk", "e1", 30, None, PLAN))
    parked(app, A, 5, now=T0 + 10)
    # A second cap within the interval does not restart the cursors again.
    assert len(meta(app, REPLICA_CURSORS_TABLE)) == 1


async def test_a_waiting_group_is_reported_once_an_interval_and_blocked_is_not(app) -> None:
    import asyncio

    from stackemic.runtime.network import runtime as runtime_module

    async def events_of(feed: Any) -> list[Any]:
        found: list[Any] = []
        while True:
            try:
                found.append(await asyncio.wait_for(feed.__anext__(), 0.05))
            except asyncio.TimeoutError:
                return [event for event in found if event.kind == "event"]

    waits = [(A, "apply_shared", "schema_mismatch"), (A, "apply_shared", "blocked")]
    async with app.live.subscribe(["network.replication"]) as feed:
        app.network.report_waiting(waits, now=T0)
        app.network.report_waiting(waits, now=T0 + 10)
        events = await events_of(feed)
        assert [
            (e.topic, e.key, e.data["kind"], e.data["table"], e.data["reason"]) for e in events
        ] == [("network.replication", A, "replication_blocked", "apply_shared", "schema_mismatch")]
        app.network.report_waiting(waits, now=T0 + runtime_module.BLOCKED_REPORT_INTERVAL_SECONDS)
        assert len(await events_of(feed)) == 1


def test_the_quarantine_api_lists_summarises_and_discards(app) -> None:
    apply_batch(app.network, shared_chain(app, 2), now=T0)
    parked(app, B, 1, now=T0 + 5)
    api = app.network.api.quarantine
    (first, second) = api.summary()
    assert (first.origin, second.origin) == tuple(sorted((A, B)))
    assert {item.origin: item.waiting for item in (first, second)} == {A: 3, B: 1}
    listed = api.list(origin=A)
    assert [(item.sequence, item.reason, item.op) for item in listed] == [
        (1, "schema_mismatch", "insert"),
        (2, "blocked", "update"),
        (3, "blocked", "update"),
    ]
    assert listed[0].schema_fingerprint == "0" * 64
    assert len(api.list(limit=2)) == 2
    with pytest.raises(ValueError):
        api.discard()
    assert api.discard(reason="awaiting_insert") == 1
    assert {item.origin for item in api.summary()} == {A}
    assert api.discard(everything=True) == 3
    assert api.summary() == ()


LEASES = LEASES_TABLE.name


def lease_change(app, pk: str, *, seq: int, origin: str):
    columns = {
        "id": pk,
        "application": "apply",
        "name": "network.x",
        "token": 1,
        "holder_node": B,
        "request_id": "r" * 32,
        "ttl_seconds": 30.0,
        "metadata": "{}",
        "acquired_at": 1.5,
        "updated_at": 2.5,
    }
    return change(app, LEASES, "insert", pk, columns, seq=seq, at=10 + seq, origin=origin)


def lease_rows(app):
    with app.database_runtime.engine.connect() as connection:
        return list(connection.execute(select(LEASES_TABLE)).mappings())


def test_a_lease_row_from_the_admin_is_applied(app) -> None:
    know_admin(app)
    result = apply_batch(app.network, [lease_change(app, "l1", seq=1, origin=ADMIN)])
    assert (result.applied, result.quarantined) == (1, 0)
    (row,) = lease_rows(app)
    assert (row["id"], row["token"], row["holder_node"]) == ("l1", 1, B)


def test_a_lease_row_from_a_non_admin_node_is_discarded(app) -> None:
    know_admin(app)
    result = apply_batch(app.network, [lease_change(app, "l1", seq=1, origin=B)])
    assert (result.applied, result.quarantined) == (1, 0)
    assert lease_rows(app) == []
    assert meta(app, CHANGES_TABLE)[0]["origin_node"] == B


def test_a_lease_row_waits_while_the_admin_is_unknown(app) -> None:
    result = apply_batch(app.network, [lease_change(app, "l1", seq=1, origin=ADMIN)])
    assert (result.applied, result.quarantined) == (0, 1)
    assert quarantine(app)[(ADMIN, 1)]["reason"] == "unknown_admin"


@pytest.mark.parametrize("bad", [None, True, 0, 2])
def test_a_change_without_a_valid_transaction_id_is_quarantined(app, bad) -> None:
    sealed = change(app, "apply_owned", "insert", "r1", full("r1"), seq=1, at=10)
    if bad is None:
        del sealed["txn"]
    else:
        sealed["txn"] = bad
    result = apply_batch(app.network, [sealed])
    assert (result.applied, result.quarantined) == (0, 1)
    assert quarantine(app)[(A, 1)]["reason"] == "invalid_change"


def test_a_live_transaction_keeps_its_lane_when_the_batch_falls_back_to_single_changes(
    tmp_path,
) -> None:
    # The orphan child fails the integrity check, so the batch applies one change at a time; the
    # lane of each change must still come from its whole transaction in the batch.
    app = make_app(tmp_path, live=(ApplyShared,))
    try:
        result = apply_batch(
            app.network,
            [
                change(app, "apply_owned", "insert", "o1", full("o1"), seq=1, at=10, txn=1),
                change(app, "apply_shared", "insert", "s1", full("s1"), seq=2, at=11, txn=1),
                change(
                    app,
                    "apply_children",
                    "insert",
                    "orphan",
                    base("orphan", parent_id="missing", label="x"),
                    seq=3,
                    at=12,
                    txn=3,
                ),
            ],
        )
        assert (result.applied, result.quarantined) == (2, 1)
        stored = meta(app, CHANGES_TABLE)
        assert [(row["origin_seq"], row["lane"]) for row in stored] == [(1, "live"), (2, "live")]
    finally:
        app.database_runtime.engine.dispose()


def test_a_remote_transaction_with_a_live_change_is_stored_in_the_live_lane(tmp_path) -> None:
    app = make_app(tmp_path, live=(ApplyShared,))
    try:
        result = apply_batch(
            app.network,
            [
                change(app, "apply_owned", "insert", "o1", full("o1"), seq=1, at=10, txn=1),
                change(app, "apply_shared", "insert", "s1", full("s1"), seq=2, at=11, txn=1),
                change(app, "apply_owned", "insert", "o2", full("o2"), seq=3, at=12, txn=3),
            ],
        )
        assert result.applied == 3
        stored = meta(app, CHANGES_TABLE)
        assert [(row["origin_seq"], row["txn_seq"], row["lane"]) for row in stored] == [
            (1, 1, "live"),
            (2, 1, "live"),
            (3, 3, "bulk"),
        ]
    finally:
        app.database_runtime.engine.dispose()


@pytest.fixture
def admin_app(tmp_path):
    value = make_app(tmp_path, "admin-written", admin_written=(ApplyShared,))
    know_admin(value)
    yield value
    value.database_runtime.engine.dispose()


def test_a_change_of_an_admin_written_table_from_a_member_is_discarded(admin_app) -> None:
    result = apply_batch(
        admin_app.network,
        [
            change(
                admin_app,
                "apply_shared",
                "insert",
                "s1",
                full("s1", title="member"),
                seq=1,
                at=10,
                origin=B,
            )
        ],
    )
    assert (result.applied, result.quarantined) == (1, 0)
    assert table_rows(admin_app, ApplyShared) == {}


def test_a_change_of_an_admin_written_table_from_the_admin_applies(admin_app) -> None:
    apply_batch(
        admin_app.network,
        [
            change(
                admin_app,
                "apply_shared",
                "insert",
                "s1",
                full("s1", title="admin"),
                seq=1,
                at=10,
                origin=ADMIN,
            ),
            change(
                admin_app,
                "apply_shared",
                "insert",
                "s2",
                full("s2", title="member"),
                seq=1,
                at=11,
                origin=B,
            ),
        ],
    )
    assert set(table_rows(admin_app, ApplyShared)) == {"s1"}
