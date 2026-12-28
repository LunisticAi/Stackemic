"""Boot wiring of the embedding runtime."""

from __future__ import annotations

from typing import Any, Callable

from stackemic.embeddings.runtime import EmbeddingRuntime


def configure_embedded_indexes(instance: Any) -> None:
    """Build the vector model of every embedded index of the application models."""

    from stackemic.vectors.embedded import embedded_index_specs
    from stackemic.vectors.embedded_models import build_embedded_model

    instance.embedded_indexes = {}
    seen: set[type] = set()
    for stack in tuple(getattr(instance, "_stacks", ()) or ()):
        get_models = getattr(stack, "get_models", None)
        candidates = [stack, *(get_models() if callable(get_models) else ())]
        for model in candidates:
            if not isinstance(model, type) or model in seen:
                continue
            seen.add(model)
            for spec in embedded_index_specs(model):
                label = model.__name__
                if instance.vector_backend is None:
                    raise TypeError(
                        f"{label} has Embedded columns; pass Stackemic(..., vectors=...)"
                    )
                if instance.jobs is None:
                    raise TypeError(f"{label} has Embedded columns; pass Stackemic(..., jobs=...)")
                if spec.embedding not in instance.embedding_runtime.names:
                    raise TypeError(
                        f"{label} embedded index {spec.index!r} selects unknown embedding "
                        f"{spec.embedding!r}"
                    )
                identity = instance.embedding_runtime.identity(spec.embedding)
                instance.embedded_indexes[(model, spec.index)] = build_embedded_model(
                    spec, identity
                )


def configure_embedding_runtime(instance: Any) -> None:
    """Create the one embedding runtime of an application."""

    instance.embedding_runtime = EmbeddingRuntime(
        dict(instance.embeddings),
        cache=instance.embedding_cache,
        instrumentor_resolver=lambda: getattr(instance, "_telemetry_instrumentor", None),
    )


def embedded_outbox_managed(instance: Any) -> Callable[[], bool]:
    """Return the predicate that lets the embedded-index outbox enqueue a sync job.

    It is true inside a managed Stackemic transaction or a durable job boundary of
    `instance`, because `jobs.enqueue` accepts only those.
    """

    from stackemic.runtime.jobs.execution import current_job_execution
    from stackemic.runtime.serve.execution.scope import current_execution_scope

    def managed() -> bool:
        scope = current_execution_scope()
        if scope is not None and scope.app is instance:
            return True
        parent = current_job_execution()
        return parent is not None and parent.runtime is instance.jobs

    return managed
