"""Core sync/mutation helper for vector operations.

VectorSync wraps a VectorBackend to provide higher-level mutation
primitives: upsert, delete, optimize, reindex, ensure_schema, and health.
"""

from __future__ import annotations

import weakref
from collections import defaultdict
from dataclasses import dataclass
from datetime import timedelta
from typing import Any, Dict, Iterable, List, NamedTuple, Optional, Tuple, Type

from stackemic.core.identity.tenancy import current_tenant, qualify_tenant_identity
from stackemic.embeddings.identity import EmbeddingIdentity
from stackemic.embeddings.runtime import EmbeddingRuntime

from .backend import (
    VectorBackend,
    VectorCompatibilityError,
    VectorError,
    VectorIndexNotFoundError,
    VectorRebuildRequiredError,
)
from .identity import VectorSchemaIdentity, vector_metric, vector_schema_identity
from .model import VectorModel
from .toolkit import canonical_field_type


class _CreatePlan(NamedTuple):
    index_name: str
    dimension: int
    metric: str
    config: Dict[str, Any]
    schema_identity: VectorSchemaIdentity
    embedding_identity: EmbeddingIdentity | None


# Successful read-time compatibility checks: backend -> {(index name, embedding fingerprint)}.
_COMPATIBLE: "weakref.WeakKeyDictionary[Any, set[tuple[str, str]]]" = weakref.WeakKeyDictionary()


def is_query_compatible(backend: Any, index_name: str, fingerprint: str) -> bool:
    try:
        return (index_name, fingerprint) in _COMPATIBLE.get(backend, ())
    except TypeError:
        return False


def remember_query_compatible(backend: Any, index_name: str, fingerprint: str) -> None:
    try:
        _COMPATIBLE.setdefault(backend, set()).add((index_name, fingerprint))
    except TypeError:
        pass


def forget_query_compatibility(backend: Any, index_name: str) -> None:
    try:
        known = _COMPATIBLE.get(backend)
    except TypeError:
        return
    if known:
        known.difference_update({entry for entry in known if entry[0] == index_name})


class VectorSync:
    """Sync/mutation helper wrapping a VectorBackend.

    Provides higher-level operations on top of the raw backend:
    schema reconciliation, upsert, delete, reindex, and health checks.

    Usage:
        sync = VectorSync(backend)
        await sync.ensure_schema(MyModel)
        count = await sync.upsert("my_index", vectors=[...])
    """

    def __init__(self, backend: VectorBackend, embeddings: EmbeddingRuntime | None = None) -> None:
        self._backend = backend
        self._embeddings = embeddings

    @property
    def backend(self) -> VectorBackend:
        """Return the bound backend instance."""
        return self._backend

    @property
    def embeddings(self) -> EmbeddingRuntime | None:
        """Return the bound embedding runtime, if any."""
        return self._embeddings

    def _create_plan(self, model_cls: Type[VectorModel], **config: Any) -> "_CreatePlan":
        """Compute how this model's index is created and what it must be compatible with."""

        index_name = model_cls.resolve_tablename()
        dimension = _require_dimension(model_cls)
        create_config = dict(config)
        requested_metric = create_config.pop("metric", None)
        create_config.setdefault("vector_column", model_cls.get_embedding_field())
        _apply_model_schema_config(create_config, model_cls)
        embedding_identity = _model_embedding_identity(self._embeddings, model_cls)
        schema_identity = vector_schema_identity(model_cls, embedding_identity)
        create_config.setdefault("schema_fingerprint", schema_identity.fingerprint)
        if embedding_identity is not None:
            create_config.setdefault("embedding_fingerprint", embedding_identity.fingerprint)
            create_config.setdefault("embedding_provider", embedding_identity.provider)
            create_config.setdefault("embedding_model", embedding_identity.model)
            create_config.setdefault("embedding_revision", embedding_identity.revision)
        metric = vector_metric(model_cls)
        if requested_metric is not None and requested_metric != metric:
            raise VectorCompatibilityError(
                f"{model_cls.__name__} declares metric {metric!r}; "
                f"runtime override {requested_metric!r} is forbidden"
            )
        return _CreatePlan(
            index_name, dimension, metric, create_config, schema_identity, embedding_identity
        )

    async def require_query_compatible(self, model_cls: Type[VectorModel]) -> None:
        """Raise when the index was built with another embedding than the runtime uses.

        A missing index passes: it has no rows to compare. A success is remembered per
        backend, index, and runtime embedding fingerprint.
        """

        name = model_cls.get_embedding_name()
        if name is None or self._embeddings is None or name not in self._embeddings.names:
            return
        identity = self._embeddings.identity(name)
        index_name = model_cls.resolve_tablename()
        if is_query_compatible(self._backend, index_name, identity.fingerprint):
            return
        try:
            info = await self._backend.get_index_info(index_name)
        except VectorIndexNotFoundError:
            return
        config = info.config if isinstance(info.config, dict) else {}
        actual = config.get("embedding_fingerprint")
        if actual != identity.fingerprint:
            raise VectorRebuildRequiredError(
                f"{model_cls.__name__} index was built with embedding "
                f"{actual or 'missing'}; the runtime uses {identity.fingerprint}. "
                f"Run Vectors.rebuild({model_cls.__name__})."
            )
        remember_query_compatible(self._backend, index_name, identity.fingerprint)

    async def ensure_schema(
        self,
        model_cls: Type[VectorModel],
        **config: Any,
    ) -> None:
        """Ensure the vector index exists for the given model.

        Checks for an existing index via the backend; creates one if
        missing using the model's embedding dimension.

        Args:
            model_cls: VectorModel subclass with ``__tablename__`` and a
                ``Vector[dimensions]`` field.
            **config: Backend-specific index creation overrides.

        Raises:
            VectorError: If the model has no embedding dimension.
        """
        plan = self._create_plan(model_cls, **config)
        index_name = plan.index_name
        dimension = plan.dimension
        metric = plan.metric
        create_config = plan.config
        schema_identity = plan.schema_identity
        embedding_identity = plan.embedding_identity

        try:
            info = await self._backend.get_index_info(index_name)
        except VectorIndexNotFoundError:
            try:
                await self._backend.create_index(
                    name=index_name,
                    dimension=dimension,
                    metric=metric,
                    **create_config,
                )
            except Exception as create_error:
                try:
                    info = await self._backend.get_index_info(index_name)
                except Exception:
                    raise create_error
                _require_compatible_index(
                    model_cls,
                    info,
                    expected_dimension=dimension,
                    expected_metric=metric,
                    expected_schema_fingerprint=schema_identity.fingerprint,
                    expected_embedding=embedding_identity,
                )
        else:
            _require_compatible_index(
                model_cls,
                info,
                expected_dimension=dimension,
                expected_metric=metric,
                expected_schema_fingerprint=schema_identity.fingerprint,
                expected_embedding=embedding_identity,
            )
        await _ensure_fts_index(self._backend, index_name, model_cls)
        await _ensure_filter_indexes(self._backend, index_name, model_cls)

    async def upsert(
        self,
        index_name: str,
        vectors: Iterable[Any],
        metadata: Optional[Iterable[Dict[str, Any]]] = None,
    ) -> int:
        """Insert or update vectors in an index.

        Args:
            index_name: Target index name.
            vectors: Iterable of vectors.
            metadata: Optional iterable of metadata dicts per vector.

        Returns:
            Number of vectors upserted.

        Raises:
            VectorDimensionMismatchError: If vector dimensions mismatch.
            VectorIndexNotFoundError: If the index does not exist.
            VectorError: On other backend errors.
        """
        if current_tenant() is not None:
            raise VectorError(
                "Raw vector upsert is forbidden in a trusted tenant context; "
                "use add() or add_all() with a tenant-scoped VectorModel"
            )
        return await self._backend.upsert_vectors(
            index_name=index_name,
            vectors=vectors,
            metadata=metadata,
        )

    async def add(self, instance: VectorModel) -> int:
        """Insert or update one VectorModel instance."""
        return await self.add_all([instance])

    async def add_all(self, instances: Iterable[VectorModel]) -> int:
        """Insert or update VectorModel instances, grouped by model/table."""
        grouped: Dict[Type[VectorModel], List[Dict[str, Any]]] = defaultdict(list)
        pending: Dict[str, List[Tuple[VectorModel, str, str]]] = defaultdict(list)
        materialized: List[VectorModel] = []
        for instance in instances:
            if not isinstance(instance, VectorModel):
                raise TypeError("VectorSync.add_all() expects VectorModel instances")
            materialized.append(instance)

            model_cls = type(instance)
            _constrain_vector_tenant(instance)
            vector_field = model_cls.get_embedding_field()
            values = getattr(instance, "__dict__", {}) or {}
            if vector_field not in values or values.get(vector_field) is None:
                roles = model_cls._get_role_fields()
                text_field = roles.get("text_field")
                if text_field is not None:
                    text_value = values.get(text_field)
                    if text_value is not None:
                        embedding_name = model_cls.get_embedding_name()
                        if embedding_name is None:
                            raise VectorError(
                                f'{model_cls.__name__} must select an embedding with Embed[Literal["name"]]'
                            )
                        pending[embedding_name].append((instance, vector_field, text_value))

        for embedding_name, items in pending.items():
            if self._embeddings is None:
                raise VectorError(
                    f"Text embedding {embedding_name!r} requires Stackemic(..., embeddings=...)"
                )
            vectors = await self._embeddings.embed(
                embedding_name, [text for _, _, text in items], role="document"
            )
            for (instance, vector_field, _), vector in zip(items, vectors):
                setattr(instance, vector_field, vector)

        for instance in materialized:
            grouped[type(instance)].append(_serialize_vector_model(instance))

        total = 0
        for model_cls, rows in grouped.items():
            await self.ensure_schema(model_cls)
            count = await self._backend.upsert_vectors(
                index_name=model_cls.resolve_tablename(),
                vectors=rows,
                metadata=None,
            )
            total += count
            if _model_has_fts(model_cls):
                await self._backend.optimize_index(model_cls.resolve_tablename())
        return total

    async def reconcile(
        self,
        model_cls: Type[VectorModel],
        *,
        scope: Dict[str, Any],
        revision: str,
        rows: Iterable[VectorModel],
    ) -> "ReconcileResult":
        """Replace one revisioned model scope without deleting before upsert succeeds."""

        spec = model_cls.get_vector_spec()
        key_field = _required_role(spec, "upsert_key", model_cls)
        scope_field = _required_role(spec, "scope_key", model_cls)
        revision_field = _required_role(spec, "revision_key", model_cls)
        if set(scope) != {scope_field}:
            raise VectorError(
                f"{model_cls.__name__} reconciliation scope must contain only '{scope_field}'"
            )
        scope_value = scope[scope_field]
        if scope_value is None:
            raise VectorError("Vector reconciliation scope value must not be None")
        if not isinstance(revision, str) or not revision.strip():
            raise VectorError("Vector reconciliation revision must be a non-empty string")

        normalized_rows = list(rows)
        new_ids: set[str] = set()
        for row in normalized_rows:
            if not isinstance(row, model_cls):
                raise TypeError(f"Vectors.reconcile() expects {model_cls.__name__} instances")
            _constrain_vector_tenant(row)
            supplied_scope = getattr(row, scope_field, None)
            if supplied_scope != scope_value:
                raise VectorError(
                    f"{model_cls.__name__}.{scope_field} must equal reconciliation scope"
                )
            supplied_revision = getattr(row, revision_field, None)
            if supplied_revision != revision:
                raise VectorError(
                    f"{model_cls.__name__}.{revision_field} must equal reconciliation revision"
                )
            row_id = getattr(row, key_field, None)
            if row_id is None or not str(row_id):
                raise VectorError(f"{model_cls.__name__}.{key_field} must not be empty")
            normalized_id = _stored_vector_identity(model_cls, row_id)
            if normalized_id in new_ids:
                raise VectorError(f"Duplicate vector reconciliation key: {normalized_id}")
            new_ids.add(normalized_id)

        await self.ensure_schema(model_cls)
        scan_filters = {scope_field: scope_value}
        tenant = current_tenant()
        tenant_key = _vector_tenant_key(model_cls)
        if tenant_key is not None:
            if tenant is None:
                raise VectorError("Tenant-scoped vector models require a trusted tenant context")
            scan_filters[tenant_key] = tenant
        existing: List[Dict[str, Any]] = []
        cursor: str | None = None
        snapshot: str | None = None
        while True:
            page = await self._backend.scan_rows(
                model_cls.resolve_tablename(),
                filters=scan_filters,
                fields=[key_field, revision_field],
                page_size=1_000,
                cursor=cursor,
                snapshot=snapshot,
            )
            if snapshot is not None and page.snapshot != snapshot:
                raise VectorError("Vector reconciliation snapshot changed during scan")
            snapshot = page.snapshot
            existing.extend(page.items)
            cursor = page.next_cursor
            if cursor is None:
                break
        existing_ids = {
            str(row[key_field])
            for row in existing
            if isinstance(row, dict) and row.get(key_field) is not None
        }
        existing_revisions = {
            str(row[revision_field])
            for row in existing
            if isinstance(row, dict) and row.get(revision_field) is not None
        }
        if existing_ids == new_ids and (not new_ids or existing_revisions == {revision}):
            return ReconcileResult(revision=revision, upserted=0, deleted=0, unchanged=True)

        upserted = await self.add_all(normalized_rows) if normalized_rows else 0
        stale_ids = sorted(existing_ids - new_ids)
        deleted = 0
        if stale_ids:
            deleted = await self._backend.delete_vectors(
                index_name=model_cls.resolve_tablename(),
                ids=stale_ids,
                filters=_tenant_delete_filters(model_cls),
            )
        return ReconcileResult(
            revision=revision,
            upserted=upserted,
            deleted=deleted,
            unchanged=False,
        )

    async def delete(
        self,
        target: Any,
        ids: Optional[List[str]] = None,
    ) -> int:
        """Delete vectors by ID, by VectorModel class and IDs, or by VectorModel instance.

        In a trusted tenant context a tenant-scoped model deletes only the rows of the current
        tenant. Every ID is qualified with the tenant, and the backend call also names the
        tenant field, so the delete cannot reach a row of another tenant. A model class with
        ``ids`` deletes all of them in one backend call.

        Args:
            target: Target index name, VectorModel class, or VectorModel instance.
            ids: List of vector IDs to delete when target is an index/model class.

        Returns:
            Number of vectors deleted. An empty ``ids`` list deletes nothing.

        Raises:
            VectorIndexNotFoundError: If the index does not exist.
            VectorError: If a tenant-scoped model is used outside a trusted tenant context, or
                an index name or a model without a tenant field is used inside one.
        """
        tenant = current_tenant()
        if isinstance(target, VectorModel):
            _constrain_vector_tenant(target)
        elif isinstance(target, type) and issubclass(target, VectorModel):
            if _vector_tenant_key(target) is not None:
                if tenant is None:
                    raise VectorError(
                        "Tenant-scoped vector models require a trusted tenant context"
                    )
            elif tenant is not None:
                raise VectorError(
                    "Raw vector delete is forbidden in a trusted tenant context; "
                    "use a tenant-scoped VectorModel"
                )
        elif tenant is not None:
            raise VectorError(
                "Raw vector delete is forbidden in a trusted tenant context; "
                "use a tenant-scoped VectorModel"
            )
        index_name, resolved_ids = _resolve_delete_target(target, ids)
        if not resolved_ids:
            return 0
        return await self._backend.delete_vectors(
            index_name=index_name,
            ids=resolved_ids,
            filters=_tenant_delete_filters(target),
        )

    async def optimize(
        self,
        model_cls: Type[VectorModel],
        *,
        cleanup_older_than: Optional[timedelta] = None,
    ) -> None:
        """Compact the index of a model, for example after a large delete.

        The declared filter indexes of the model are created first when they are missing, and
        compaction then adds the new rows to every index.

        Compaction covers the whole table, so a tenant-scoped model cannot be optimized from
        a trusted tenant context. Call it outside the tenant scope.

        Args:
            model_cls: VectorModel subclass.
            cleanup_older_than: Remove table versions older than this age. ``None`` keeps the
                backend default: seven days for LanceDB, one hour for SQLite vectors. A scan that started on a removed version fails
                with "Vector scan snapshot is unavailable", so keep the age longer than any
                scan in progress.

        Raises:
            TypeError: If ``model_cls`` is not a VectorModel class.
            VectorError: If a tenant-scoped model is optimized from a trusted tenant context.
            VectorIndexNotFoundError: If the index does not exist.
        """
        if not (isinstance(model_cls, type) and issubclass(model_cls, VectorModel)):
            raise TypeError("optimize target must be a VectorModel class")
        if current_tenant() is not None and _vector_tenant_key(model_cls) is not None:
            raise VectorError(
                "Tenant-scoped vector indexes cannot be optimized from a tenant request"
            )
        index_name = model_cls.resolve_tablename()
        await _ensure_filter_indexes(self._backend, index_name, model_cls)
        await self._backend.optimize_index(index_name, cleanup_older_than=cleanup_older_than)

    async def reindex(
        self,
        model_cls: Type[VectorModel],
        **config: Any,
    ) -> None:
        """Drop and recreate the index for the given model.

        Silently proceeds if no existing index is found.

        Args:
            model_cls: VectorModel subclass.
            **config: Backend-specific index creation configuration.

        Raises:
            VectorError: If the model has no embedding dimension.
        """
        _require_dimension(model_cls)
        if _vector_tenant_key(model_cls) is not None:
            raise VectorError(
                f"{model_cls.__name__} is tenant scoped; its index cannot be reindexed"
            )
        plan = self._create_plan(model_cls, **config)
        index_name = plan.index_name
        dimension = plan.dimension
        metric = plan.metric
        create_config = plan.config

        try:
            await self._backend.delete_index(index_name)
        except VectorIndexNotFoundError:
            pass
        forget_query_compatibility(self._backend, index_name)

        await self._backend.create_index(
            name=index_name,
            dimension=dimension,
            metric=metric,
            **create_config,
        )
        await _ensure_fts_index(self._backend, index_name, model_cls)
        await _ensure_filter_indexes(self._backend, index_name, model_cls)

    async def health(self) -> Dict[str, Any]:
        """Check backend health by listing indexes.

        Returns:
            Dict with ``"status"`` (``"ok"`` or ``"error"``),
            ``"index_count"`` (int) on success, and ``"detail"``
            on failure.
        """
        try:
            indexes = await self._backend.list_indexes()
            return {
                "status": "ok",
                "index_count": len(indexes),
            }
        except VectorError as exc:
            return {
                "status": "error",
                "detail": str(exc),
            }


__all__ = [
    "ReconcileResult",
    "VectorSync",
]


@dataclass(frozen=True)
class ReconcileResult:
    revision: str
    upserted: int
    deleted: int
    unchanged: bool


def _required_role(spec: Dict[str, Any], role: str, model_cls: Type[VectorModel]) -> str:
    value = spec.get(role)
    if isinstance(value, str) and value:
        return value
    raise VectorError(f"{model_cls.__name__} must declare a {role} field")


def _vector_tenant_key(model_cls: Type[VectorModel]) -> str | None:
    spec = model_cls.get_vector_spec()
    if not isinstance(spec, dict):
        return None
    key = spec.get("tenant_key")
    return key if isinstance(key, str) and key else None


def _constrain_vector_tenant(instance: VectorModel) -> None:
    tenant = current_tenant()
    key = _vector_tenant_key(type(instance))
    if key is None:
        return
    if tenant is None:
        raise VectorError("Tenant-scoped vector models require a trusted tenant context")
    supplied = getattr(instance, key, None)
    if supplied is not None and str(supplied) != tenant:
        raise VectorError(f"Client tenant override is forbidden for vector field {key}")
    setattr(instance, key, tenant)


def _require_dimension(model_cls: Type[VectorModel]) -> int:
    dimension = model_cls.get_embedding_dimension()
    if type(dimension) is not int or dimension <= 0:
        raise VectorError(f"{model_cls.__name__} has no vector dimension configured")
    return dimension


def _apply_model_schema_config(config: Dict[str, Any], model_cls: Type[VectorModel]) -> None:
    spec = model_cls.get_vector_spec() if hasattr(model_cls, "get_vector_spec") else {}
    if isinstance(spec, dict):
        upsert_key = spec.get("upsert_key")
        if isinstance(upsert_key, str) and upsert_key:
            config.setdefault("upsert_key", upsert_key)
    declared = _declared_schema_fields(model_cls, config.get("vector_column"))
    if declared:
        config.setdefault("schema_fields", declared)


def _model_embedding_identity(
    embeddings: EmbeddingRuntime | None,
    model_cls: Type[VectorModel],
) -> EmbeddingIdentity | None:
    name = model_cls.get_embedding_name()
    if name is None:
        return None
    if embeddings is None or name not in embeddings.names:
        raise VectorCompatibilityError(
            f"{model_cls.__name__} selects embedding {name!r}, which is not configured; "
            "pass it through Stackemic(..., embeddings={...})"
        )
    identity = embeddings.identity(name)
    if not isinstance(identity, EmbeddingIdentity):
        raise VectorCompatibilityError(f"Embedding {name!r} returned no stable EmbeddingIdentity")
    if identity.dimensions != model_cls.get_embedding_dimension():
        raise VectorCompatibilityError(
            f"{model_cls.__name__} embedding dimensions do not match provider identity"
        )
    return identity


def _require_compatible_index(
    model_cls: Type[VectorModel],
    info: Any,
    *,
    expected_dimension: int,
    expected_metric: str,
    expected_schema_fingerprint: str,
    expected_embedding: EmbeddingIdentity | None,
) -> None:
    if info.dimension != expected_dimension:
        raise VectorCompatibilityError(
            f"{model_cls.__name__} index dimension mismatch: "
            f"expected {expected_dimension}, got {info.dimension}"
        )
    if info.metric != expected_metric:
        raise VectorCompatibilityError(
            f"{model_cls.__name__} index metric mismatch: "
            f"expected {expected_metric}, got {info.metric}"
        )
    config = info.config if isinstance(info.config, dict) else {}
    actual_schema = config.get("schema_fingerprint")
    if actual_schema != expected_schema_fingerprint:
        raise VectorCompatibilityError(
            f"{model_cls.__name__} index schema fingerprint mismatch: "
            f"expected {expected_schema_fingerprint}, got {actual_schema or 'missing'}"
        )
    if expected_embedding is not None:
        actual_embedding = config.get("embedding_fingerprint")
        if actual_embedding != expected_embedding.fingerprint:
            raise VectorCompatibilityError(
                f"{model_cls.__name__} index embedding fingerprint mismatch: "
                f"expected {expected_embedding.fingerprint}, got {actual_embedding or 'missing'}"
            )
    expected_vector_field = model_cls.get_embedding_field()
    actual_vector_field = config.get("actual_vector_field")
    if actual_vector_field != expected_vector_field:
        raise VectorCompatibilityError(
            f"{model_cls.__name__} index vector field mismatch: "
            f"expected {expected_vector_field}, got {actual_vector_field or 'missing'}"
        )
    expected_fields = _expected_schema_field_names(model_cls)
    actual_fields = config.get("actual_field_names")
    if not isinstance(actual_fields, list) or set(actual_fields) != expected_fields:
        rendered = sorted(actual_fields) if isinstance(actual_fields, list) else "missing"
        raise VectorCompatibilityError(
            f"{model_cls.__name__} index fields mismatch: "
            f"expected {sorted(expected_fields)}, got {rendered}"
        )
    expected_types = _expected_schema_field_types(model_cls)
    actual_types = config.get("actual_field_types")
    if not isinstance(actual_types, dict) or actual_types != expected_types:
        raise VectorCompatibilityError(
            f"{model_cls.__name__} index field types mismatch: "
            f"expected {expected_types}, got {actual_types or 'missing'}"
        )


async def _ensure_filter_indexes(
    backend: VectorBackend,
    index_name: str,
    model_cls: Type[VectorModel],
) -> None:
    spec = model_cls.get_vector_spec() if hasattr(model_cls, "get_vector_spec") else {}
    indexes = spec.get("filter_indexes") if isinstance(spec, dict) else None
    if not isinstance(indexes, dict) or not indexes:
        return
    await backend.ensure_filter_indexes(index_name=index_name, indexes=dict(indexes))


async def _ensure_fts_index(
    backend: VectorBackend,
    index_name: str,
    model_cls: Type[VectorModel],
) -> None:
    spec = model_cls.get_vector_spec() if hasattr(model_cls, "get_vector_spec") else {}
    fts = spec.get("fts") if isinstance(spec, dict) else None
    if not isinstance(fts, dict):
        return
    field = fts["field"]
    index_config = dict(fts.get("index") or {})
    index_config.setdefault("stem", False)
    await backend.ensure_fts_index(
        index_name=index_name,
        field=field,
        **index_config,
    )


def _model_has_fts(model_cls: Type[VectorModel]) -> bool:
    spec = model_cls.get_vector_spec() if hasattr(model_cls, "get_vector_spec") else {}
    return isinstance(spec, dict) and isinstance(spec.get("fts"), dict)


def _declared_schema_fields(
    model_cls: Type[VectorModel],
    vector_column: Any,
) -> List[Dict[str, str]]:
    fields = getattr(model_cls, "__fields__", {}) or {}
    local_annotations = getattr(model_cls, "__annotations__", {}) or {}
    declared: List[Dict[str, str]] = []
    for name, info in fields.items():
        if name.startswith("_") or name == vector_column or name == "id":
            continue
        if name in {"created_at", "updated_at"} and name not in local_annotations:
            continue
        py_type = info.get("python_type", "Any")
        declared.append({"name": name, "type": getattr(py_type, "__name__", str(py_type))})
    return declared


def _expected_schema_field_names(model_cls: Type[VectorModel]) -> set[str]:
    vector_field = model_cls.get_embedding_field()
    names = {"id", vector_field}
    names.update(field["name"] for field in _declared_schema_fields(model_cls, vector_field))
    spec = model_cls.get_vector_spec()
    upsert_key = spec.get("upsert_key") if isinstance(spec, dict) else None
    if isinstance(upsert_key, str) and upsert_key:
        names.add(upsert_key)
    return names


def _expected_schema_field_types(model_cls: Type[VectorModel]) -> Dict[str, str]:
    vector_field = model_cls.get_embedding_field()
    result = {
        "id": "str",
        vector_field: f"vector<float32,{model_cls.get_embedding_dimension()}>",
    }
    for field in _declared_schema_fields(model_cls, vector_field):
        result[field["name"]] = canonical_field_type(field["type"])
    return result


def _serialize_vector_model(instance: VectorModel) -> Dict[str, Any]:
    model_cls = type(instance)
    vector_field = model_cls.get_embedding_field()
    values = getattr(instance, "__dict__", {}) or {}
    if vector_field not in values or values.get(vector_field) is None:
        raise VectorError(
            f"{model_cls.__name__} instance must include vector field '{vector_field}'"
        )

    fields = getattr(model_cls, "__fields__", {}) or {}
    local_annotations = getattr(model_cls, "__annotations__", {}) or {}
    row: Dict[str, Any] = {}
    for name, info in fields.items():
        if name in {"created_at", "updated_at"} and name not in local_annotations:
            continue
        if name in values and values[name] is not None:
            if info.get("has_default", False) and values[name] is info.get("default"):
                continue
            row[name] = values[name]
    for name, value in values.items():
        if name in {"created_at", "updated_at"} and name not in local_annotations:
            continue
        if name not in row and not name.startswith("_") and value is not None:
            row[name] = value

    spec = model_cls.get_vector_spec() if hasattr(model_cls, "get_vector_spec") else {}
    upsert_key = spec.get("upsert_key") if isinstance(spec, dict) else None
    if "id" in row:
        row["id"] = str(row["id"])
    if isinstance(upsert_key, str) and upsert_key in row:
        row[upsert_key] = str(row[upsert_key])
    tenant = current_tenant()
    tenant_key = _vector_tenant_key(model_cls)
    if tenant is not None and tenant_key is not None:
        identity_key = upsert_key if isinstance(upsert_key, str) and upsert_key else "id"
        for key in {"id", identity_key}:
            if key in row:
                row[key] = qualify_tenant_identity(tenant, row[key])
    return row


def _resolve_delete_target(target: Any, ids: Optional[List[str]]) -> tuple[str, List[str]]:
    if isinstance(target, VectorModel):
        if ids is not None:
            raise TypeError("ids must not be passed when deleting a VectorModel instance")
        model_cls = type(target)
        return model_cls.resolve_tablename(), [_vector_model_identity(target)]
    if isinstance(target, type) and issubclass(target, VectorModel):
        if ids is None:
            raise TypeError("ids are required when deleting by VectorModel class")
        return target.resolve_tablename(), [_stored_vector_identity(target, value) for value in ids]
    if not isinstance(target, str):
        raise TypeError(
            "delete target must be an index name, VectorModel class, or VectorModel instance"
        )
    if ids is None:
        raise TypeError("ids are required when deleting by index name")
    return target, [str(value) for value in ids]


def _tenant_delete_filters(target: Any) -> Dict[str, Any] | None:
    """Return the tenant condition that a delete of a tenant-scoped model must also match."""

    model_cls = type(target) if isinstance(target, VectorModel) else target
    if not (isinstance(model_cls, type) and issubclass(model_cls, VectorModel)):
        return None
    tenant = current_tenant()
    key = _vector_tenant_key(model_cls)
    if tenant is None or key is None:
        return None
    return {key: tenant}


def _vector_model_identity(instance: VectorModel) -> str:
    model_cls = type(instance)
    spec = model_cls.get_vector_spec() if hasattr(model_cls, "get_vector_spec") else {}
    key = spec.get("upsert_key") if isinstance(spec, dict) else None
    attr = key if isinstance(key, str) and key else "id"
    if not hasattr(instance, attr):
        raise VectorError(f"{model_cls.__name__} instance has no vector identity field '{attr}'")
    return _stored_vector_identity(model_cls, getattr(instance, attr))


def _stored_vector_identity(model_cls: Type[VectorModel], value: Any) -> str:
    identity = str(value)
    tenant = current_tenant()
    if tenant is not None and _vector_tenant_key(model_cls) is not None:
        return str(qualify_tenant_identity(tenant, identity))
    return identity
