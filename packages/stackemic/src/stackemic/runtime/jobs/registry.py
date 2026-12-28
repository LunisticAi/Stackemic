from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Callable, Mapping

from stackemic.core.models.decorators import trusted_endpoint_original
from stackemic.mesh.admission import JobPolicy


@dataclass(frozen=True)
class JobOperationSpec:
    id: str
    stack_name: str
    owner: str
    method_name: str
    path: str
    handler: Callable[..., Any]
    application_id: str | None = None
    schedule: Any = None
    queue: str = "local"
    max_running: int | None = None
    policy: JobPolicy = JobPolicy()
    #: The requirements of the decorator; a value of ``enqueue`` replaces one of them.
    requirements: Mapping[str, Any] = field(default_factory=dict)
    # The execution pipeline reads a job spec as a route spec: no HTTP method, no watchers.
    http_method: str = "JOB"
    watchers: None = None


class JobOperationRegistry:
    """Exact-identity registry for the mounted ``@job`` operations of the application graph."""

    def __init__(self, app: Any) -> None:
        specs: list[JobOperationSpec] = []
        application_ids = dict(getattr(app, "_stack_application_ids", {}) or {})
        stack_policies = dict(getattr(app, "_stack_job_policies", {}) or {})
        root_policy = getattr(app, "_root_job_policy", JobPolicy())
        for job in app.config.iter_jobs():
            handler = app.config.get_job_handler(job.id)
            metadata = getattr(handler, "_stackemic_job_metadata", None) or {}
            specs.append(
                JobOperationSpec(
                    id=job.id,
                    stack_name=job.stack_name,
                    owner=job.owner,
                    method_name=job.method_name,
                    path=job.path,
                    handler=handler,
                    application_id=application_ids.get(str(job.stack_scope_id or "")),
                    schedule=metadata.get("schedule"),
                    queue=job.queue.value if job.queue is not None else "local",
                    max_running=metadata.get("max_running"),
                    policy=JobPolicy(routing=metadata.get("routing"))
                    .over(stack_policies.get(str(job.stack_scope_id or ""), JobPolicy()))
                    .over(root_policy),
                    requirements=metadata.get("requirements") or {},
                )
            )
        self._specs = tuple(specs)
        self._by_id = {spec.id: spec for spec in specs}
        self._by_callable = {spec.handler: spec for spec in specs}

    def all(self) -> tuple[JobOperationSpec, ...]:
        return self._specs

    def resolve_callable(self, call: Callable[..., Any]) -> JobOperationSpec | None:
        if not callable(call):
            return None
        return self._by_callable.get(trusted_endpoint_original(call))

    def resolve_id(self, operation_id: str) -> JobOperationSpec | None:
        return self._by_id.get(str(operation_id))


__all__ = ["JobOperationRegistry", "JobOperationSpec"]
