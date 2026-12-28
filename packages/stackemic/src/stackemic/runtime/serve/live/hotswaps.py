"""Runtime hotswap lifecycle management for factory-generated artefact tables."""

from __future__ import annotations

import logging
import threading
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from typing import Any, Iterator, List, Mapping

from sqlalchemy import (
    JSON,
    Column,
    DateTime,
    Integer,
    MetaData,
    String,
    Table,
    text,
)
from sqlalchemy import (
    inspect as sa_inspect,
)

from stackemic.core.session import Session

_logger = logging.getLogger(__name__)

_HOTSWAP_TABLE: Table | None = None
_HOTSWAP_TABLE_LOCK = threading.Lock()


def _hotswap_metadata_table(metadata: MetaData | None = None) -> Table:
    global _HOTSWAP_TABLE
    with _HOTSWAP_TABLE_LOCK:
        if _HOTSWAP_TABLE is None:
            _HOTSWAP_TABLE = Table(
                "_stackemic_hotswap_metadata",
                metadata or MetaData(),
                Column("table_name", String(255), primary_key=True),
                Column("factory_name", String(255), nullable=False),
                Column("artefact_name", String(255), nullable=False),
                Column("selectors", JSON, nullable=False, default=dict),
                Column("fingerprint", String(255), nullable=False),
                Column("state", String(20), nullable=False, default="active"),
                Column("source_kind", String(20), nullable=False, default="template"),
                Column("first_seen", DateTime, nullable=False),
                Column("last_seen", DateTime, nullable=False),
                Column("cleanup_after_days", Integer, nullable=False, default=30),
                Column("dependencies", JSON, nullable=False, default=dict),
            )
        return _HOTSWAP_TABLE


class HotSwapRegistry:
    """Manages hotswap table lifecycle registration and cleanup.

    Provides the runtime API surface for hotswap operations. Accessed
    from endpoints via ``self.hotswaps``.
    """

    def __init__(self, app: Any) -> None:
        self._app = app
        self._table = _hotswap_metadata_table()

    def list(self) -> list[dict[str, Any]]:
        with self._session_scope() as session:
            rows = session.execute(self._table.select()).fetchall()
            return [self._row_as_dict(row) for row in rows]

    def find(self, **kwargs: Any) -> List[dict[str, Any]]:
        with self._session_scope() as session:
            query = self._table.select()
            for key, value in kwargs.items():
                col = getattr(self._table.c, key, None)
                if col is not None:
                    query = query.where(col == value)
            rows = session.execute(query).fetchall()
            return [self._row_as_dict(row) for row in rows]

    def delete(self, table_name: str) -> None:
        with self._session_scope(write=True) as session:
            deps = self._find_dependents(table_name, session=session)
            if deps:
                dep_names = [d["table_name"] for d in deps]
                raise RuntimeError(
                    f"Cannot delete hotswap table '{table_name}': "
                    f"active hotswap tables {dep_names} depend on it. "
                    "Remove or retire dependent tables first."
                )
            session.execute(self._table.delete().where(self._table.c.table_name == table_name))
            session.flush()
            self._drop_data_table(table_name, session)

    def _drop_data_table(self, table_name: str, session: Any) -> None:
        bind = self._extract_bind(session)
        engine = getattr(bind, "engine", bind)
        if not hasattr(engine, "connect"):
            return
        quoted_table = str(table_name).replace('"', '""')
        with engine.connect() as ddl_conn:
            ddl_conn.execute(text(f'DROP TABLE IF EXISTS "{quoted_table}"'))
            ddl_conn.commit()

    def import_factory(self, factory_cls_or_name: str | type) -> int:
        manifest = getattr(self._app, "_factory_manifest", []) or []
        factory_name = (
            factory_cls_or_name.__name__
            if isinstance(factory_cls_or_name, type)
            else str(factory_cls_or_name)
        )
        matched = [e for e in manifest if e.get("factory") == factory_name]
        if not matched:
            raise ValueError(f"No factory named '{factory_name}' found in the factory manifest.")
        entry = matched[0]
        if not entry.get("hotswap"):
            raise ValueError(
                f"Factory '{factory_name}' is not a hotswap factory. "
                "Only hotswap factories can be imported into the hotswap registry."
            )
        with self._session_scope(write=True):
            count = 0
            for artefact in entry.get("artefacts", []):
                self._upsert_artefact(factory_name, artefact)
                count += 1
            return count

    def cleanup_expired(self) -> int:
        with self._session_scope(write=True) as session:
            now = datetime.now(timezone.utc)
            expired = session.execute(
                self._table.select().where(self._table.c.state == "retired")
            ).fetchall()
            removed = 0
            for row in expired:
                record = self._row_as_dict(row)
                last_seen = record["last_seen"]
                if isinstance(last_seen, str):
                    last_seen = datetime.fromisoformat(last_seen)
                cleanup_days = record.get("cleanup_after_days", 30)
                cutoff = last_seen + timedelta(days=cleanup_days)
                if now < cutoff:
                    continue
                deps = self._find_dependents(record["table_name"], session=session)
                if deps:
                    continue
                self._drop_data_table(record["table_name"], session)
                session.execute(
                    self._table.delete().where(self._table.c.table_name == record["table_name"])
                )
                removed += 1
            session.flush()
            return removed

    @contextmanager
    def _session_scope(self, *, write: bool = False) -> Iterator[Any]:
        """Reuse managed execution state or own a short standalone lease."""
        current = Session.get()
        if current is not None:
            yield current
            return

        session_factory = getattr(self._app, "session_factory", None)
        if not callable(session_factory):
            raise RuntimeError(
                "Hotswap registry access requires managed execution or an app session factory."
            )

        from stackemic.runtime.services.sessions.leases import (
            close_sync_session_lease,
            open_sync_session_lease,
        )

        lease = open_sync_session_lease(session_factory)
        failure: BaseException | None = None
        with Session.use(lease.db):
            try:
                yield lease.db
                if write:
                    lease.db.commit()
            except BaseException as exc:
                failure = exc
                if write:
                    lease.db.rollback()
                raise
            finally:
                close_sync_session_lease(lease, failure)

    def _session(self) -> Any:
        return Session.require_bound()

    def _extract_bind(self, session: Any) -> Any:
        if hasattr(session, "get_bind"):
            return session.get_bind()
        if hasattr(session, "engine"):
            return session.engine
        if hasattr(session, "bind"):
            return session.bind
        return session

    def _find_dependents(self, table_name: str, session: Any) -> List[dict[str, Any]]:
        all_active = session.execute(
            self._table.select().where(self._table.c.state == "active")
        ).fetchall()
        dependents = []
        for row in all_active:
            record = self._row_as_dict(row)
            deps = record.get("dependencies", {}) or {}
            if isinstance(deps, (list, tuple)):
                if table_name in deps:
                    dependents.append(record)
            elif isinstance(deps, dict):
                if table_name in deps or table_name in deps.values():
                    dependents.append(record)
        dependents.extend(self._find_schema_dependents(table_name, session=session))
        return dependents

    def _find_schema_dependents(
        self,
        table_name: str,
        session: Any,
    ) -> List[dict[str, Any]]:
        bind = self._extract_bind(session)
        engine = getattr(bind, "engine", bind)
        try:
            inspector = sa_inspect(engine)
            table_names = set(inspector.get_table_names())
        except Exception as exc:
            _logger.warning(
                "Hotswap dependency inspection failed for engine %r: %s",
                engine,
                exc,
            )
            return []
        if table_name not in table_names:
            return []
        metadata_rows = session.execute(
            self._table.select().where(self._table.c.state == "active")
        ).fetchall()
        metadata_by_table = {
            self._row_as_dict(row)["table_name"]: self._row_as_dict(row) for row in metadata_rows
        }
        dependents: list[dict[str, Any]] = []
        for candidate in table_names:
            if candidate == table_name:
                continue
            try:
                foreign_keys = inspector.get_foreign_keys(candidate)
            except Exception as exc:
                _logger.warning(
                    "Hotswap foreign-key inspection failed for table %r: %s",
                    candidate,
                    exc,
                )
                continue
            if not any(fk.get("referred_table") == table_name for fk in foreign_keys):
                continue
            record = metadata_by_table.get(candidate)
            if record is not None:
                dependents.append(record)
            else:
                dependents.append({"table_name": candidate, "state": "active"})
        return dependents

    def _upsert_artefact(self, factory_name: str, artefact: dict[str, Any]) -> None:
        session = self._session()
        table_name = artefact.get("table_name", "")
        if not table_name:
            return

        source_kind = "template"
        source = artefact.get("source")
        if isinstance(source, Mapping):
            source_kind_value = source.get("kind")
            if source_kind_value in {"template", "dynamic"}:
                source_kind = str(source_kind_value)

        now = datetime.now(timezone.utc)
        existing = session.execute(
            self._table.select().where(self._table.c.table_name == table_name)
        ).fetchone()
        if existing is not None:
            record = self._row_as_dict(existing)
            incoming_fingerprint = artefact.get("fingerprint", table_name)
            if record.get("fingerprint") != incoming_fingerprint:
                if source_kind != "dynamic":
                    raise RuntimeError(
                        f"Cannot reconnect hotswap table '{table_name}': "
                        "fingerprint changed. Keep the generated artefact shape stable "
                        "or delete the old hotswap table explicitly."
                    )
                _logger.info("external stack changed; metadata updated: table=%s", table_name)
            session.execute(
                self._table.update()
                .where(self._table.c.table_name == table_name)
                .values(
                    factory_name=factory_name,
                    artefact_name=artefact.get("name", table_name),
                    selectors=artefact.get("selectors", {}),
                    source_kind=source_kind,
                    fingerprint=incoming_fingerprint,
                    state="active",
                    last_seen=now,
                    cleanup_after_days=artefact.get("cleanup_after_days", 30),
                    dependencies=artefact.get("dependencies", {}),
                )
            )
        else:
            session.execute(
                self._table.insert().values(
                    table_name=table_name,
                    factory_name=factory_name,
                    artefact_name=artefact.get("name", table_name),
                    selectors=artefact.get("selectors", {}),
                    fingerprint=artefact.get("fingerprint", table_name),
                    source_kind=source_kind,
                    state="active",
                    first_seen=now,
                    last_seen=now,
                    cleanup_after_days=artefact.get("cleanup_after_days", 30),
                    dependencies=artefact.get("dependencies", {}),
                )
            )

    def _row_as_dict(self, row: Any) -> dict[str, Any]:
        raw = dict(row._mapping)
        source_kind = raw.get("source_kind") or "template"
        raw["source"] = {"kind": source_kind}
        raw["retired_at"] = raw.get("last_seen") if raw.get("state") == "retired" else None
        for key, value in raw.items():
            if isinstance(value, datetime):
                raw[key] = (
                    value.isoformat()
                    if value.tzinfo
                    else value.replace(tzinfo=timezone.utc).isoformat()
                )
            elif isinstance(value, dict):
                raw[key] = dict(value)
            elif isinstance(value, list):
                raw[key] = list(value)
        return raw

    def startup_upsert(self, engine: Any | None = None) -> int:
        """Upsert all active hotswap factory artefacts at startup.

        If *engine* is provided, a fresh session is created and bound
        for the operation. Otherwise the currently bound Session is used.
        """
        from stackemic.core.session import Session as _Session

        if engine is not None:
            from stackemic.runtime.services.sessions.leases import (
                close_sync_session_lease,
                open_sync_session_lease,
            )

            lease = None
            session_factory = getattr(self._app, "session_factory", None)
            if session_factory is not None:
                lease = open_sync_session_lease(session_factory)
                db_session = lease.db
            else:
                from sqlalchemy.orm import Session as SASession

                db_session = SASession(bind=engine)
            failure: BaseException | None = None
            with _Session.use(db_session):
                try:
                    result = self._do_startup_upsert()
                    db_session.commit()
                except BaseException as exc:
                    failure = exc
                    _logger.warning(
                        "Hotswap startup upsert failed, rolling back: %s",
                        exc,
                    )
                    db_session.rollback()
                    raise
                finally:
                    if lease is None:
                        db_session.close()
                    else:
                        close_sync_session_lease(lease, failure)
            return result
        return self._do_startup_upsert()

    def _do_startup_upsert(self) -> int:
        manifest = getattr(self._app, "_factory_manifest", []) or []
        count = 0
        active_by_factory: dict[str, set[str]] = {}
        for entry in manifest:
            if not entry.get("hotswap"):
                continue
            factory_name = entry["factory"]
            active_by_factory.setdefault(factory_name, set())
            for artefact in entry.get("artefacts", []):
                self._upsert_artefact(factory_name, artefact)
                table_name = artefact.get("table_name")
                if table_name:
                    active_by_factory[factory_name].add(table_name)
                count += 1
        self._retire_missing_artefacts(active_by_factory)
        return count

    def _retire_missing_artefacts(
        self,
        active_by_factory: dict[str, set[str]],
    ) -> None:
        if not active_by_factory:
            return
        session = self._session()
        now = datetime.now(timezone.utc)
        for factory_name, active_tables in active_by_factory.items():
            rows = session.execute(
                self._table.select().where(
                    self._table.c.factory_name == factory_name,
                    self._table.c.state == "active",
                )
            ).fetchall()
            for row in rows:
                record = self._row_as_dict(row)
                table_name = record["table_name"]
                if table_name in active_tables:
                    continue
                session.execute(
                    self._table.update()
                    .where(self._table.c.table_name == table_name)
                    .values(state="retired", last_seen=now)
                )


def wire_hotswap_registry(instance: Any) -> None:
    """Attach a HotSwapRegistry to the Stackemic instance."""
    instance._hotswap_registry = HotSwapRegistry(instance)


__all__ = [
    "HotSwapRegistry",
    "wire_hotswap_registry",
]
