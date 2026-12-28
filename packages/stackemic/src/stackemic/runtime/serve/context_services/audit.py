from __future__ import annotations

from collections import deque
from contextvars import ContextVar
from dataclasses import dataclass, field
from datetime import datetime, timezone
from enum import Enum
from typing import TYPE_CHECKING, Any, Callable, ClassVar, Deque, Dict, List, Optional

if TYPE_CHECKING:
    from stackemic.runtime.stackemic import Stackemic


class AuditAction(str, Enum):
    CREATE = "create"
    UPDATE = "update"
    DELETE = "delete"


def utc_now() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


@dataclass
class AuditEntry:
    action: AuditAction
    table_name: str
    record_id: Any
    user_id: Optional[str] = None
    timestamp: datetime = field(default_factory=utc_now)
    changes: Dict[str, Any] = field(default_factory=dict)
    extra: Dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "action": self.action.value,
            "table_name": self.table_name,
            "record_id": str(self.record_id) if self.record_id else None,
            "user_id": self.user_id,
            "timestamp": self.timestamp.isoformat(),
            "changes": self.changes,
            "extra": self.extra,
        }


@dataclass(frozen=True)
class AuditContext:
    stack: str
    owner: str
    table_name: str
    endpoint: str
    path: str
    http_method: str
    request_id: Optional[str] = None
    application_id: str = "root"
    project_key: str = ""
    activation_identities: tuple[dict[str, str], ...] = ()


AUDIT_MEMORY_LIMIT = 10_000

_MISSING = object()
_current_audit_api: ContextVar[Optional["AuditAPI"]] = ContextVar(
    "stackemic_current_audit_api", default=None
)
_current_audit_context: ContextVar[Optional[AuditContext]] = ContextVar(
    "stackemic_current_audit_context", default=None
)


class AuditAPI:
    _handler: ClassVar[Optional[Callable[[AuditEntry], None]]] = None
    _user_resolver: ClassVar[Optional[Callable[[], Optional[str]]]] = None
    _enabled: ClassVar[bool] = True
    _entries: ClassVar[Deque[AuditEntry]] = deque(maxlen=AUDIT_MEMORY_LIMIT)
    # In a worker, the main process keeps the entries: (notify, request).
    _relay: ClassVar[Optional[tuple[Callable[..., None], Callable[..., Any]]]] = None

    def __init__(self, app: Optional["Stackemic"] = None, *, backend: Optional[Any] = None) -> None:
        self._app = app
        self._backend = backend

    def _resolve_backend(self) -> Any:
        return self._backend

    @property
    def app(self) -> Optional["Stackemic"]:
        return self._app

    @classmethod
    def configure(
        cls,
        *,
        handler: Optional[Callable[[AuditEntry], None]] = None,
        user_resolver: Optional[Callable[[], Optional[str]]] = None,
        enabled: bool = True,
    ) -> None:
        cls._handler = handler
        cls._user_resolver = user_resolver
        cls._enabled = enabled

    @classmethod
    def _get_current_user(cls) -> Optional[str]:
        if cls._user_resolver:
            try:
                return cls._user_resolver()
            except Exception:
                return None
        return None

    @classmethod
    def _append(cls, entry: AuditEntry) -> None:
        if not cls._enabled:
            return
        if entry.user_id is None:
            entry.user_id = cls._get_current_user()
        if cls._handler:
            cls._handler(entry)
        elif cls._relay is not None:
            cls._relay[0]("audit.append", entry)
        else:
            cls._entries.append(entry)

    @classmethod
    def relay_to(cls, notify: Callable[..., None], request: Callable[..., Any]) -> None:
        """In a worker, keep the entries in the main process."""

        cls._relay = (notify, request)

    @classmethod
    def clear_entries(cls) -> None:
        if cls._relay is not None:
            cls._relay[1]("audit.clear").result()
            return
        cls._entries.clear()

    @classmethod
    def get_entries(
        cls,
        *,
        table_name: Optional[str] = None,
        action: Optional[AuditAction] = None,
        limit: Optional[int] = None,
    ) -> List[AuditEntry]:
        entries: List[AuditEntry] = list(
            cls._entries if cls._relay is None else cls._relay[1]("audit.entries").result()
        )
        if table_name:
            entries = [entry for entry in entries if entry.table_name == table_name]
        if action:
            entries = [entry for entry in entries if entry.action == action]
        if limit:
            entries = entries[-limit:]
        return entries

    def current(self) -> "AuditAPI":
        return get_current_audit_api()

    def log(self, entry: AuditEntry) -> None:
        context = get_audit_context()
        if context is not None:
            entry.extra = {
                **entry.extra,
                "application_id": context.application_id,
                **({"project_key": context.project_key} if context.project_key else {}),
                **(
                    {
                        "activation_identities": [
                            dict(identity) for identity in context.activation_identities
                        ]
                    }
                    if context.activation_identities
                    else {}
                ),
            }
        backend = self._resolve_backend()
        if backend is not None:
            backend.log(entry)
            return
        type(self)._append(entry)

    def _resolve_table_name(self, table_name: Optional[str]) -> str:
        if isinstance(table_name, str) and table_name.strip():
            return table_name.strip()
        context = get_audit_context()
        if context is not None and context.table_name:
            return context.table_name
        raise RuntimeError(
            "Cannot infer table name outside an endpoint context. Pass `table_name=` explicitly."
        )

    def _resolve_target(
        self, table_or_record: Any, record_id: Any, table_name: Optional[str]
    ) -> tuple[str, Any]:
        if record_id is _MISSING:
            return self._resolve_table_name(table_name), table_or_record
        if table_name is not None:
            return self._resolve_table_name(table_name), record_id
        resolved_table = str(table_or_record).strip()
        if not resolved_table:
            raise ValueError("table name must be a non-empty string.")
        return resolved_table, record_id

    def log_create(
        self,
        table_or_record: Any,
        record_id: Any = _MISSING,
        *,
        table_name: Optional[str] = None,
        **extra: Any,
    ) -> None:
        resolved_table, resolved_record = self._resolve_target(
            table_or_record, record_id, table_name
        )
        self.log(
            AuditEntry(
                action=AuditAction.CREATE,
                table_name=resolved_table,
                record_id=resolved_record,
                extra=extra,
            )
        )

    def log_update(
        self,
        table_or_record: Any,
        record_id: Any = _MISSING,
        *,
        changes: Optional[Dict[str, Any]] = None,
        table_name: Optional[str] = None,
        **extra: Any,
    ) -> None:
        resolved_table, resolved_record = self._resolve_target(
            table_or_record, record_id, table_name
        )
        self.log(
            AuditEntry(
                action=AuditAction.UPDATE,
                table_name=resolved_table,
                record_id=resolved_record,
                changes=changes or {},
                extra=extra,
            )
        )

    def log_delete(
        self,
        table_or_record: Any,
        record_id: Any = _MISSING,
        *,
        table_name: Optional[str] = None,
        **extra: Any,
    ) -> None:
        resolved_table, resolved_record = self._resolve_target(
            table_or_record, record_id, table_name
        )
        self.log(
            AuditEntry(
                action=AuditAction.DELETE,
                table_name=resolved_table,
                record_id=resolved_record,
                extra=extra,
            )
        )


def set_current_audit_api(api: AuditAPI) -> None:
    _current_audit_api.set(api)


def get_current_audit_api() -> AuditAPI:
    api = _current_audit_api.get()
    if api is None:
        raise RuntimeError(
            "No active audit context. Use the injected `audit` endpoint parameter or `api.audit`."
        )
    return api


def peek_current_audit_api() -> Optional[AuditAPI]:
    return _current_audit_api.get()


def clear_current_audit_api() -> None:
    _current_audit_api.set(None)


def set_audit_context(context: AuditContext) -> None:
    _current_audit_context.set(context)


def get_audit_context() -> Optional[AuditContext]:
    return _current_audit_context.get()


def clear_audit_context() -> None:
    _current_audit_context.set(None)


__all__ = [
    "AuditAction",
    "AuditEntry",
    "AuditAPI",
    "AuditContext",
    "set_current_audit_api",
    "get_current_audit_api",
    "peek_current_audit_api",
    "clear_current_audit_api",
    "set_audit_context",
    "get_audit_context",
    "clear_audit_context",
]
