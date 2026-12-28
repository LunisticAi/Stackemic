"""Which changes of a row still decide its state: the rule of compaction and of the log."""

from __future__ import annotations

from typing import Any, Mapping, Sequence

from sqlalchemy import func, select

from stackemic.mesh.schema import CHANGES_TABLE


def covering(
    policy: str, owner: str | None, changes: Sequence[Mapping[str, Any]]
) -> set[tuple[str, int]]:
    """Keys of the changes of one row that still decide its state; every other change is redundant.

    Each change carries ``column_names``, the list of the columns it writes. The state of a row
    is a function of the set of its changes that does not depend on the order of arrival (see
    ``apply``): the newest life event (insert or delete, by clock) decides whether the row
    exists; if it is an insert, each column has the value of the newest write at or after that
    insert. A change that is not the newest write of anything cannot change that result, whatever
    other changes arrive later, so it is redundant. The kept changes are:

    - the newest life event; a delete alone when it is the newest (the row has no values);
    - after an insert, the newest update of each column.

    ``owner`` is the replica owner for the ``owner`` policy. A node that has never seen the
    owner has no use for the inserts and updates of any other node, because apply ignores them.
    A delete of another node is different: a node that still holds the row of an earlier owner
    needs the delete of that owner before it can take the insert of the current owner (apply
    quarantines that insert until then), and that delete exists on no other peer once every peer
    has compacted it. So the newest delete of each other origin stays, one per origin and row.
    Without a known owner, or without an insert of the owner in the log, keep all.
    """

    everything = {(change["origin_node"], change["origin_seq"]) for change in changes}
    if policy != "owner":
        return _decided(changes)
    if owner is None:
        return everything
    owned = [change for change in changes if change["origin_node"] == owner]
    if not any(change["op"] == "insert" for change in owned):
        return everything
    newest_delete: dict[str, Mapping[str, Any]] = {}
    for change in changes:
        origin = change["origin_node"]
        if (
            origin != owner
            and change["op"] == "delete"
            and (origin not in newest_delete or change["hlc"] > newest_delete[origin]["hlc"])
        ):
            newest_delete[origin] = change
    return _decided(owned) | {
        (change["origin_node"], change["origin_seq"]) for change in newest_delete.values()
    }


def _decided(changes: Sequence[Mapping[str, Any]]) -> set[tuple[str, int]]:
    """The newest life event of ``changes`` and, after an insert, the newest update of each column."""

    life = [change for change in changes if change["op"] in ("insert", "delete")]
    newest = max(life, key=lambda change: change["hlc"]) if life else None
    if newest is not None and newest["op"] == "delete":
        return {(newest["origin_node"], newest["origin_seq"])}
    floor = newest["hlc"] if newest is not None else ""
    keep = {(newest["origin_node"], newest["origin_seq"])} if newest is not None else set()
    best: dict[str, tuple[str, tuple[str, int]]] = {}
    for change in changes:
        if change["op"] != "update" or change["hlc"] <= floor:
            continue
        for column_name in change["column_names"]:
            if column_name not in best or change["hlc"] > best[column_name][0]:
                best[column_name] = (change["hlc"], (change["origin_node"], change["origin_seq"]))
    return keep | {key for _, key in best.values()}


def column_names() -> Any:
    """The names of the columns a change writes: the keys of its JSON ``columns``."""

    names = func.json_each(CHANGES_TABLE.c.columns).table_valued("key")
    return select(func.json_group_array(names.c.key)).select_from(names).scalar_subquery()


__all__ = ["column_names", "covering"]
