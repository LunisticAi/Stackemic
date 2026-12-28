"""Shared lifecycle scope for every managed Stackemic execution."""

from __future__ import annotations

import logging
from contextlib import ExitStack
from contextvars import Context, ContextVar, Token
from typing import Any, Awaitable, Callable, cast

import anyio

from stackemic.core.context.endpoint import (
    clear_current_endpoint_context,
    get_current_endpoint_context,
    set_current_endpoint_context,
)
from stackemic.core.contracts.cancellation import ExecutionCancellation
from stackemic.core.contracts.commit import CommitPolicy
from stackemic.core.errors import ExecutionScopeClosedError, ExplicitCommitRefused
from stackemic.core.identity.tenancy import current_tenant, set_current_tenant
from stackemic.core.session import Session, root_endpoint_call
from stackemic.core.session.commit import use_managed_commit_controller
from stackemic.databases.pool import on_serving_loop, run_off_serving_loop
from stackemic.databases.sqlite_locks import database_owner, interrupt_statements_on_stop
from stackemic.embeddings.proxy import Embeddings
from stackemic.runtime.serve.context_services.audit import (
    clear_audit_context,
    clear_current_audit_api,
    get_audit_context,
    peek_current_audit_api,
    set_audit_context,
    set_current_audit_api,
)
from stackemic.runtime.serve.context_services.events import (
    clear_current_events_api,
    clear_event_context,
    get_event_context,
    peek_current_events_api,
    set_current_events_api,
    set_event_context,
)
from stackemic.runtime.serve.context_services.transactions import TransactionCallbacks
from stackemic.vectors.proxy import Vectors

from .context import (
    build_audit_context,
    build_endpoint_context,
    build_event_context,
    resolve_vector_backend,
)
from .lifecycle import (
    ExecutionSessionLease,
    acquire_execution_session,
    close_execution_session,
    handle_commit,
    handle_rollback,
)

_logger = logging.getLogger(__name__)
_current_execution_scope: ContextVar[ExecutionScope | None] = ContextVar(
    "stackemic_managed_execution_scope",
    default=None,
)


def _current_task_id() -> int | None:
    """Return the id of the running async task, or None outside an async task."""
    try:
        return int(anyio.get_current_task().id)
    except RuntimeError:
        return None


class ExecutionScope:
    """Own or reuse one transaction and all request-scoped runtime bindings.

    A scope joins the active scope only for a structured nested call: a call made
    by a task that the active scope admits. The task that entered a scope is
    admitted, and ``run_in_caller_context`` admits the task that runs a joined
    call. Any other task, such as one that ``asyncio.create_task`` started during
    a request, copies the active scope but opens its own root transaction.
    """

    def __init__(
        self,
        *,
        app: Any,
        config: Any,
        bindings: Any,
        operation_spec: Any,
        execution_request: Any,
        transaction: TransactionCallbacks | None = None,
        detached: bool = False,
        deadline: float | None = None,
        cancellation: ExecutionCancellation | None = None,
        commit_policy: CommitPolicy | None = None,
    ) -> None:
        self.app = app
        self.config = config
        self.bindings = bindings
        self.operation_spec = operation_spec
        self.execution_request = execution_request
        self.transaction = transaction
        self.commit_policy = (
            commit_policy if commit_policy is not None else operation_spec.commit_policy
        )
        self.detached = bool(detached)
        self.cancellation = cancellation or ExecutionCancellation(deadline=deadline)
        self.lease: ExecutionSessionLease | None = None
        self.endpoint_context: Any = None
        self.owns_transaction = False
        self.closed = False
        # A pool worker tells the main process before the handler commits by itself.
        self.on_explicit_commit: Callable[[], None] | None = None
        self._admitted_tasks: set[int] = set()
        self._parent: ExecutionScope | None = None
        self._successful = False
        self._failure: BaseException | None = None
        self._scope_token: Token[ExecutionScope | None] | None = None
        self._binding_stack = ExitStack()
        self._previous_events_api: Any = None
        self._previous_event_context: Any = None
        self._previous_audit_api: Any = None
        self._previous_audit_context: Any = None
        self._previous_endpoint_context: Any = None
        self._previous_tenant: str | None = None
        self._captured_bindings = False
        self._stop_interrupts: Callable[[], None] | None = None

    @property
    def deadline(self) -> float | None:
        return self.cancellation.deadline

    @deadline.setter
    def deadline(self, value: float | None) -> None:
        self.cancellation.deadline = value

    @property
    def db(self) -> Any:
        return self.lease.db if self.lease is not None else None

    async def __aenter__(self) -> ExecutionScope:
        try:
            active = _current_execution_scope.get()
            self._parent = (
                active
                if not self.detached
                and active is not None
                and active.app is self.app
                and active.admits_current_task()
                else None
            )
            if self._parent is None:
                self.lease = await acquire_execution_session(self.bindings.session_dependency)
                self.owns_transaction = True
                self._stop_interrupts = interrupt_statements_on_stop(
                    self.lease.db, self.cancellation
                )
                self.transaction = self.transaction or TransactionCallbacks()
            else:
                self.lease = self._parent.lease
                self.transaction = self._parent.transaction

            if self.transaction is None:
                self.transaction = TransactionCallbacks()

            self.endpoint_context = build_endpoint_context(
                route_spec=self.operation_spec,
                execution_request=self.execution_request,
                transaction=self.transaction,
                events_api=self.bindings.events_api,
                audit_api=self.bindings.audit_api,
                app=self.app,
                capability_app=getattr(self.bindings, "owner_app", None),
                cancellation=self.cancellation,
            )

            self._capture_previous_bindings()
            self._captured_bindings = True
            self._binding_stack.enter_context(Session.use(self.db))
            self._binding_stack.enter_context(use_managed_commit_controller(self))
            self._binding_stack.enter_context(database_owner(self._database_owner_label()))
            if self._parent is None:
                self._binding_stack.enter_context(root_endpoint_call())
            vector_owner = getattr(self.bindings, "owner_app", None) or self.app
            vector_backend = (
                Vectors.get() if self._parent is not None else resolve_vector_backend(vector_owner)
            )
            self._binding_stack.enter_context(Vectors.use(vector_backend))
            embedding_runtime = (
                Embeddings.get()
                if self._parent is not None
                else getattr(vector_owner, "embedding_runtime", None)
            )
            self._binding_stack.enter_context(Embeddings.use(embedding_runtime))
            self._bind_operation_context()
            self._scope_token = _current_execution_scope.set(self)
            self._admit_current_task()
            return self
        except BaseException as exc:
            self.closed = True
            if self.owns_transaction:
                with anyio.CancelScope(shield=True):
                    await self._rollback_safely(exc)
                    await close_execution_session(self.lease, exc)
            self._end_interrupts()
            if self._captured_bindings:
                self._restore_bindings()
            else:
                self._binding_stack.close()
            raise

    def mark_success(self) -> None:
        self._successful = True
        self._failure = None

    def mark_failed(self, exc: BaseException | None) -> None:
        self._successful = False
        self._failure = exc

    async def __aexit__(
        self,
        _exc_type: type[BaseException] | None,
        exc: BaseException | None,
        _traceback: Any,
    ) -> None:
        failure = exc or self._failure
        finalization_error: BaseException | None = None
        try:
            if self.owns_transaction:
                transaction = cast(TransactionCallbacks, self.transaction)
                with anyio.CancelScope(shield=True):
                    if failure is None and self._successful:
                        try:
                            self.cancellation.raise_if_cancelled()
                            if self.commit_policy is CommitPolicy.EXPLICIT_ONLY:
                                transaction.discard()
                                self.cancellation.complete()
                            else:
                                await transaction.run()
                                await self._flush_on_handler_thread()
                                self.cancellation.complete()
                                await handle_commit(self.db)
                        except BaseException as finalization_failure:
                            failure = finalization_failure
                            finalization_error = finalization_failure
                            await self._rollback_safely(finalization_failure)
                    else:
                        transaction.discard()
                        await self._rollback_safely(failure)

                    try:
                        await close_execution_session(self.lease, failure)
                    except BaseException as close_error:
                        if failure is None:
                            finalization_error = close_error
                        else:
                            _logger.exception(
                                "Session finalizer failed while handling %s",
                                type(failure).__name__,
                                exc_info=close_error,
                            )
        finally:
            self.closed = True
            self._admitted_tasks.clear()
            self._end_interrupts()
            self._restore_bindings()

        if finalization_error is not None:
            raise finalization_error

    async def _flush_on_handler_thread(self) -> None:
        """Write the pending rows while a stop can still win.

        The flush takes the write lock, so the caller of a synchronous handler gets its
        timeout at the deadline and not after the lock wait. The caller of an async handler
        runs this code itself and waits for the commit in any case.
        """
        flush = getattr(self.db, "flush", None)
        if callable(flush) and not on_serving_loop():
            await run_off_serving_loop(flush)

    def _end_interrupts(self) -> None:
        stop, self._stop_interrupts = self._stop_interrupts, None
        if stop is not None:
            stop()

    def admits_current_task(self) -> bool:
        """Return whether a call from the running task may join this open scope."""
        return not self.closed and _current_task_id() in self._admitted_tasks

    def _admit_current_task(self) -> int | None:
        task_id = _current_task_id()
        if task_id is not None:
            self._admitted_tasks.add(task_id)
        return task_id

    def _database_owner_label(self) -> str:
        owner = getattr(self.operation_spec, "owner", "")
        method = getattr(self.operation_spec, "method_name", "")
        label = f"{owner}.{method}" if owner else str(method or "operation")
        request_id = getattr(self.execution_request, "request_id", None)
        return f"{label} request {request_id}" if request_id else label

    def _refuse_closed(self) -> None:
        if not self.closed:
            return
        owner = getattr(self.operation_spec, "owner", "")
        method = getattr(self.operation_spec, "method_name", "")
        raise ExecutionScopeClosedError(
            f"Session.commit() ran after {owner}.{method} finished, so its transaction "
            "is closed. A task started during a call keeps a copy of that call's "
            "context. Call stacks from the task through api.astack() or api.stack(): "
            "each call opens its own transaction."
        )

    async def _rollback_safely(self, failure: BaseException | None) -> None:
        try:
            await handle_rollback(self.db)
        except BaseException as rollback_error:
            if failure is None:
                raise
            _logger.exception(
                "Session rollback failed while handling %s",
                type(failure).__name__,
                exc_info=rollback_error,
            )

    def _capture_previous_bindings(self) -> None:
        self._previous_events_api = peek_current_events_api()
        self._previous_event_context = get_event_context()
        self._previous_audit_api = peek_current_audit_api()
        self._previous_audit_context = get_audit_context()
        self._previous_endpoint_context = get_current_endpoint_context()
        self._previous_tenant = current_tenant()

    def _bind_operation_context(self) -> None:
        set_current_events_api(self.bindings.events_api)
        set_event_context(
            build_event_context(
                route_spec=self.operation_spec,
                execution_request=self.execution_request,
                events_api=self.bindings.events_api,
                project_key=str(getattr(self.bindings, "project_key", "") or ""),
            )
        )
        set_current_audit_api(self.bindings.audit_api)
        set_audit_context(
            build_audit_context(
                route_spec=self.operation_spec,
                execution_request=self.execution_request,
                config=self.config,
                audit_api=self.bindings.audit_api,
                default_stack_name=getattr(self.app, "name", "stack"),
                project_key=str(getattr(self.bindings, "project_key", "") or ""),
            )
        )
        set_current_endpoint_context(self.endpoint_context)
        watcher_tenant = (getattr(self.execution_request, "ctx", None) or {}).get("watcher_tenant")
        if watcher_tenant is not None:
            set_current_tenant(watcher_tenant)

    def _restore_bindings(self) -> None:
        if self._scope_token is not None:
            _current_execution_scope.reset(self._scope_token)
            self._scope_token = None

        set_current_tenant(self._previous_tenant)

        if self._previous_endpoint_context is None:
            clear_current_endpoint_context()
        else:
            set_current_endpoint_context(self._previous_endpoint_context)

        if self._previous_audit_context is None:
            clear_audit_context()
        else:
            set_audit_context(self._previous_audit_context)
        if self._previous_audit_api is None:
            clear_current_audit_api()
        else:
            set_current_audit_api(self._previous_audit_api)

        if self._previous_event_context is None:
            clear_event_context()
        else:
            set_event_context(self._previous_event_context)
        if self._previous_events_api is None:
            clear_current_events_api()
        else:
            set_current_events_api(self._previous_events_api)

        self._binding_stack.close()

    def can_commit_explicitly(self, *, nested: bool) -> bool:
        return (
            self.owns_transaction
            and not nested
            and self.commit_policy is not CommitPolicy.RUNTIME_ONLY
        )

    def _flush(self) -> Any:
        self._refuse_closed()
        flush = getattr(self.db, "flush", None)
        if callable(flush):
            return flush()
        return None

    def _refuse_runtime_only_commit(self, *, nested: bool) -> None:
        if self.owns_transaction and not nested and self.commit_policy is CommitPolicy.RUNTIME_ONLY:
            owner = getattr(self.operation_spec, "owner", "")
            method = getattr(self.operation_spec, "method_name", "")
            raise ExplicitCommitRefused(
                f"Session.commit() is not allowed in {owner}.{method}: the route declares "
                "idempotency, so the runtime owns its single commit. Remove the "
                "Session.commit() call or remove idempotency from the route."
            )

    def commit_explicitly(self, *, nested: bool) -> Any:
        """Apply the authored root/nested commit ownership contract.

        A root commit is refused after the deadline or a stop request, before and
        after the commit callbacks, so a detached request always rolls back.
        A commit through a closed scope raises ``ExecutionScopeClosedError``.
        """
        self._refuse_closed()
        self._refuse_runtime_only_commit(nested=nested)
        if not self.can_commit_explicitly(nested=nested):
            return self._flush()

        transaction = cast(TransactionCallbacks, self.transaction)
        if transaction.requires_async:
            return self.commit_explicitly_async(nested=nested)
        self.cancellation.raise_if_cancelled()
        transaction.run_sync()
        self.cancellation.raise_if_cancelled()
        self._announce_explicit_commit()
        commit = getattr(self.db, "commit", None)
        if not callable(commit):
            return None
        return commit()

    async def commit_explicitly_async(self, *, nested: bool) -> Any:
        """Await callbacks and the database at an explicit root commit boundary.

        On a serving event loop the flush or commit of a synchronous session runs in a worker
        thread, so a SQLite lock wait lasts up to the busy timeout and never stalls the loop.
        """
        self._refuse_closed()
        self._refuse_runtime_only_commit(nested=nested)
        if not self.can_commit_explicitly(nested=nested):
            flush = getattr(self.db, "flush", None)
            return await run_off_serving_loop(flush) if callable(flush) else None

        transaction = cast(TransactionCallbacks, self.transaction)
        self.cancellation.raise_if_cancelled()
        await transaction.run()
        self.cancellation.raise_if_cancelled()
        self._announce_explicit_commit()
        await handle_commit(self.db)
        return None

    def _announce_explicit_commit(self) -> None:
        if self.on_explicit_commit is not None:
            self.on_explicit_commit()


def current_execution_scope() -> ExecutionScope | None:
    """Return the active scope for the current task, if any."""
    return _current_execution_scope.get()


def joins_active_scope(app: Any) -> bool:
    """Return whether a call from the running task joins the active scope of ``app``.

    A nested call that crosses a thread or portal boundary then uses the caller's
    session and transaction instead of opening its own.
    """
    active = _current_execution_scope.get()
    return active is not None and active.app is app and active.admits_current_task()


async def run_in_caller_context(
    context: Context, call: Callable[[], Awaitable[Any]], *, join: bool
) -> Any:
    """Await ``call`` in the current task after applying the caller's context variables.

    Only ``join`` admits the current task to the caller's scope. Without it, the call
    sees the caller's variables but opens its own root transaction, like a call from a
    task that ``asyncio.create_task`` started.

    Apply the variables inside the running task, not around a new event loop: the
    copied context also carries the caller loop's async-library marker.
    """
    for variable, value in context.items():
        variable.set(value)
    scope = _current_execution_scope.get() if join else None
    task_id = scope._admit_current_task() if scope is not None else None
    try:
        return await call()
    finally:
        if scope is not None and task_id is not None:
            scope._admitted_tasks.discard(task_id)


__all__ = [
    "ExecutionScope",
    "current_execution_scope",
    "joins_active_scope",
    "run_in_caller_context",
]
