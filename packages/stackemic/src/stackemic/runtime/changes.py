"""Dispatch of row changes to the live feed and to change hooks after commit."""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING, Any, Callable, Iterable, Sequence

import sqlalchemy
from sqlalchemy import event
from sqlalchemy.orm import Session as SqlSession

from stackemic.core.contracts.changes import PENDING_CHANGES, RowChange, note_change

if TYPE_CHECKING:
    from stackemic.live import LiveBus
    from stackemic.plugins.sdk.contribution import ChangeHook

logger = logging.getLogger("stackemic.changes")


class ChangeDispatcher:
    """Collect the local changes of each session and dispatch them after commit."""

    def __init__(self, hooks: Sequence[ChangeHook], live: LiveBus) -> None:
        self._hooks = tuple(hooks)
        self._live = live
        self._send: Callable[..., None] | None = None

    def forward_to(self, send: Callable[..., None]) -> None:
        """Send committed changes to the main process in place of dispatching them."""

        self._send = send

    def install(self, session_local: Any) -> None:
        event.listen(session_local, "after_flush", self._after_flush)
        event.listen(session_local, "after_commit", self._after_commit)
        event.listen(session_local, "after_rollback", self._after_rollback)

    def _after_flush(self, session: SqlSession, flush_context: Any) -> None:
        # A worker cannot know the hooks and subscribers of the main process.
        if self._send is None and not self._hooks and not self._live.has_table_subscribers():
            return
        # During ``after_flush`` these collections still show the state from before the flush.
        for operation, objects in (
            ("insert", session.new),
            ("delete", session.deleted),
            (
                "update",
                [
                    obj
                    for obj in session.dirty
                    if session.is_modified(obj, include_collections=False)
                ],
            ),
        ):
            for obj in objects:
                if getattr(obj, "__table__", None) is None:
                    continue
                row_id = str(sqlalchemy.inspect(obj).mapper.primary_key_from_instance(obj)[0])
                note_change(
                    session,
                    RowChange(obj.__table__.name, row_id, operation, "local", None),  # type: ignore[arg-type]
                )

    def _after_commit(self, session: SqlSession) -> None:
        changes = session.info.pop(PENDING_CHANGES, None)
        if not changes:
            return
        if self._send is not None:
            self._send("changes.committed", changes)
        else:
            self.dispatch(changes)

    def _after_rollback(self, session: SqlSession) -> None:
        session.info.pop(PENDING_CHANGES, None)

    def dispatch(self, changes: Iterable[RowChange]) -> None:
        for change in changes:
            try:
                self._live.publish(
                    f"tables.{change.table}",
                    key=change.row_id,
                    data={
                        "operation": change.operation,
                        "origin": change.origin,
                        "node_id": change.node_id,
                    },
                )
            except Exception:
                logger.exception("live publish failed")
            for hook in self._hooks:
                if not hook.matches(change.table):
                    continue
                try:
                    hook.run(change)
                except Exception:
                    logger.exception("change hook failed")


__all__ = ["ChangeDispatcher"]
