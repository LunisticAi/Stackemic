from __future__ import annotations

import sys
from types import ModuleType
from typing import Any, Dict, List, Optional
from unittest.mock import MagicMock

import pytest
from stackemic.core.context.capabilities import (
    AuthCapability,
    EndpointCapabilities,
)
from stackemic.core.context.endpoint import EndpointContext
from stackemic.core.context.values import Ctx
from stackemic.core.contracts.config import RouteOptions, RouteSpec, TypeInfo
from stackemic.vectors import (
    Key,
    Tenant,
    Vector,
    VectorError,
    VectorIndexNotFoundError,
    VectorModel,
    Vectors,
)
from stackemic.vectors.backend import VectorBackend
from stackemic.vectors.endpoints import VectorEndpoints, _resolve_vector_model
from stackemic.vectors.results import IndexInfo, SearchResult, SearchResults

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


class VectorDoc(VectorEndpoints, VectorModel):
    __tablename__ = "test_docs"

    emb: Vector[128]


class TenantVectorDoc(VectorEndpoints, VectorModel):
    __tablename__ = "test_tenant_docs"

    id: Key[str]
    tenant_id: Tenant[str]
    emb: Vector[128]


def _route_spec(
    owner: str = "VectorDoc",
    method_name: str = "search",
    http_method: str = "GET",
    handler=None,
) -> RouteSpec:
    return RouteSpec(
        id=f"{owner}:{http_method}:/{owner.lower()}/{method_name}",
        owner=owner,
        path=f"/{owner.lower()}/{method_name}",
        http_method=http_method,
        method_name=method_name,
        type_info=TypeInfo(),
        options=RouteOptions(),
        handler=handler,
    )


def _context(
    owner: str = "VectorDoc",
    method_name: str = "search",
    http_method: str = "GET",
    handler=None,
) -> EndpointContext:
    return EndpointContext(
        app=None,
        request=None,
        route_spec=_route_spec(
            owner=owner,
            method_name=method_name,
            http_method=http_method,
            handler=handler,
        ),
        _ctx=Ctx(),
        _plugins=Ctx(),
        _capabilities=EndpointCapabilities(
            auth=AuthCapability(name="auth", enabled=False),
        ),
    )


class FakeSearchBackend:
    """Minimal backend with precise query return."""

    def __init__(self) -> None:
        self.search_results = SearchResults(
            results=[
                SearchResult(
                    id="r1",
                    score=0.95,
                    metadata={"text": "first result"},
                ),
                SearchResult(
                    id="r2",
                    score=0.87,
                    metadata={"text": "second result"},
                ),
            ],
            total=2,
        )

    async def query(self, query, **options: Any) -> SearchResults:
        return self.search_results

    async def delete_index(self, name: str) -> None:
        pass

    async def create_index(
        self,
        name: str,
        dimension: int,
        metric: str = "cosine",
        **config: Any,
    ) -> IndexInfo:
        return IndexInfo(name=name, dimension=dimension, metric=metric)

    async def get_index_info(self, name: str) -> IndexInfo:
        raise VectorIndexNotFoundError(name)

    async def list_indexes(self) -> List[IndexInfo]:
        return []

    async def upsert_vectors(
        self,
        index_name: str,
        vectors: List[Any],
        metadata: Optional[List[Dict[str, Any]]] = None,
    ) -> int:
        return len(vectors)

    async def delete_vectors(self, index_name: str, ids: List[str], *, filters: Any = None) -> int:
        return len(ids)


# ---------------------------------------------------------------------------
# Config discovery
# ---------------------------------------------------------------------------


class TestEndpointConfig:
    """VectorEndpoints are discoverable via get_config()."""

    def test_vector_endpoints_appear_in_http_methods(self):
        http = VectorDoc.get_config()["http_methods"]
        assert "search" in http
        assert http["search"]["http_method"] == "GET"
        assert http["search"]["route"] == "search"
        assert http["search"]["is_async"] is True

        assert "reindex" in http
        assert http["reindex"]["http_method"] == "POST"
        assert http["reindex"]["route"] == "reindex"
        assert http["reindex"]["is_async"] is True

        assert "delete_index" in http
        assert http["delete_index"]["http_method"] == "DELETE"
        assert http["delete_index"]["route"] == "index"
        assert http["delete_index"]["is_async"] is True

    def test_vector_endpoints_count(self):
        http = VectorDoc.get_config()["http_methods"]
        assert len(http) == 3


# ---------------------------------------------------------------------------
# Search endpoint
# ---------------------------------------------------------------------------


class TestSearchEndpoint:
    def setup_method(self):
        Vectors.clear()

    def teardown_method(self):
        Vectors.clear()

    @pytest.mark.asyncio
    async def test_search_returns_results(self):
        backend = FakeSearchBackend()
        ctx = _context(method_name="search", http_method="GET")

        with Vectors.use(backend):
            results = await VectorDoc.search(
                ctx,
                query_vector=[0.1, 0.2, 0.3],
                top_k=5,
                filters={"status": "active"},
            )

        assert len(results) == 2
        assert results[0]["id"] == "r1"
        assert results[0]["score"] == 0.95
        assert results[0]["text"] == "first result"
        assert results[1]["id"] == "r2"

    @pytest.mark.asyncio
    async def test_search_uses_stable_loaded_module_snapshot(self, monkeypatch: pytest.MonkeyPatch):
        class MutationSensitiveModules(dict[str, Any]):
            def values(self):
                raise RuntimeError("dictionary changed size during iteration")

        backend = FakeSearchBackend()
        ctx = _context(method_name="search", http_method="GET")
        monkeypatch.setattr(sys, "modules", MutationSensitiveModules(sys.modules))

        with Vectors.use(backend):
            results = await VectorDoc.search(ctx, query_vector=[0.1, 0.2, 0.3])

        assert len(results) == 2

    @pytest.mark.asyncio
    async def test_search_default_top_k(self):
        backend = FakeSearchBackend()
        ctx = _context(method_name="search", http_method="GET")

        with Vectors.use(backend):
            results = await VectorDoc.search(ctx, query_vector=[0.1, 0.2, 0.3])

        assert len(results) == 2

    @pytest.mark.asyncio
    async def test_search_no_filters(self):
        backend = FakeSearchBackend()
        ctx = _context(method_name="search", http_method="GET")

        with Vectors.use(backend):
            results = await VectorDoc.search(ctx, query_vector=[0.1, 0.2])

        assert len(results) == 2


def test_vector_model_resolution_uses_stable_module_snapshot() -> None:
    injected_name = "_stackemic_vector_resolution_injected"

    class ImportingModule(ModuleType):
        def __getattr__(self, name: str) -> Any:
            sys.modules[injected_name] = ModuleType(injected_name)
            raise AttributeError(name)

    trigger_name = "_stackemic_vector_resolution_trigger"
    sys.modules[trigger_name] = ImportingModule(trigger_name)
    try:
        with pytest.raises(RuntimeError, match="Cannot resolve VectorModel subclass"):
            _resolve_vector_model(_context(owner="MissingVectorDoc"))
    finally:
        sys.modules.pop(trigger_name, None)
        sys.modules.pop(injected_name, None)

    @pytest.mark.asyncio
    async def test_search_empty_results(self):
        backend = FakeSearchBackend()
        backend.search_results = SearchResults(results=[], total=0)
        ctx = _context(method_name="search", http_method="GET")

        with Vectors.use(backend):
            results = await VectorDoc.search(ctx, query_vector=[0.1, 0.2])

        assert results == []

    @pytest.mark.asyncio
    async def test_search_raises_when_unbound(self):
        ctx = _context(method_name="search", http_method="GET")
        Vectors.clear()

        with pytest.raises(RuntimeError, match="No Vectors backend bound"):
            await VectorDoc.search(ctx, query_vector=[0.1, 0.2])


# ---------------------------------------------------------------------------
# Reindex endpoint
# ---------------------------------------------------------------------------


class TestReindexEndpoint:
    def setup_method(self):
        Vectors.clear()

    def teardown_method(self):
        Vectors.clear()

    @pytest.mark.asyncio
    async def test_reindex_drops_and_creates_index(self):
        backend = MagicMock(spec=VectorBackend)
        backend.get_index_info.side_effect = VectorIndexNotFoundError("test_docs")
        backend.delete_index.return_value = None
        backend.create_index.return_value = IndexInfo(name="test_docs", dimension=128)
        ctx = _context(method_name="reindex", http_method="POST")

        with Vectors.use(backend):
            result = await VectorDoc.reindex(ctx)

        assert result == {"status": "ok", "message": "Reindexed VectorDoc"}
        backend.delete_index.assert_called_once_with("test_docs")
        call = backend.create_index.call_args.kwargs
        assert call["name"] == "test_docs"
        assert call["dimension"] == 128
        assert call["metric"] == "cosine"
        assert call["vector_column"] == "emb"
        assert len(call["schema_fingerprint"]) == 64

    @pytest.mark.asyncio
    async def test_reindex_silent_when_no_existing_index(self):
        backend = MagicMock(spec=VectorBackend)
        backend.get_index_info.side_effect = VectorIndexNotFoundError("test_docs")
        backend.delete_index.side_effect = VectorIndexNotFoundError("test_docs")
        backend.create_index.return_value = IndexInfo(name="test_docs", dimension=128)
        ctx = _context(method_name="reindex", http_method="POST")

        with Vectors.use(backend):
            result = await VectorDoc.reindex(ctx)

        assert result["status"] == "ok"
        backend.create_index.assert_called_once()

    @pytest.mark.asyncio
    async def test_reindex_raises_when_unbound(self):
        ctx = _context(method_name="reindex", http_method="POST")
        Vectors.clear()

        with pytest.raises(RuntimeError, match="No Vectors backend bound"):
            await VectorDoc.reindex(ctx)


# ---------------------------------------------------------------------------
# Delete-index endpoint
# ---------------------------------------------------------------------------


class TestDeleteIndexEndpoint:
    def setup_method(self):
        Vectors.clear()

    def teardown_method(self):
        Vectors.clear()

    @pytest.mark.asyncio
    async def test_delete_index_calls_backend(self):
        backend = MagicMock(spec=VectorBackend)
        backend.delete_index.return_value = None
        ctx = _context(method_name="delete_index", http_method="DELETE")

        with Vectors.use(backend):
            result = await VectorDoc.delete_index(ctx)

        assert result == {"status": "ok", "message": "Deleted index test_docs"}
        backend.delete_index.assert_called_once_with("test_docs")

    @pytest.mark.asyncio
    async def test_delete_index_silent_when_not_found(self):
        backend = MagicMock(spec=VectorBackend)
        backend.delete_index.side_effect = VectorIndexNotFoundError("test_docs")
        ctx = _context(method_name="delete_index", http_method="DELETE")

        with Vectors.use(backend):
            result = await VectorDoc.delete_index(ctx)

        assert result["status"] == "ok"
        backend.delete_index.assert_called_once_with("test_docs")

    @pytest.mark.asyncio
    async def test_delete_index_raises_when_unbound(self):
        ctx = _context(method_name="delete_index", http_method="DELETE")
        Vectors.clear()

        with pytest.raises(RuntimeError, match="No Vectors backend bound"):
            await VectorDoc.delete_index(ctx)


# ---------------------------------------------------------------------------
# Admin role and tenant refusal
# ---------------------------------------------------------------------------


class TestAdminEndpointGuards:
    def setup_method(self):
        Vectors.clear()

    def teardown_method(self):
        Vectors.clear()

    def test_reindex_declares_the_admin_permission(self):
        policies = VectorDoc.get_config()["http_methods"]["reindex"]["policies"]
        assert policies["auth"]["permissions"] == ["admin"]

    def test_delete_index_declares_the_admin_permission(self):
        policies = VectorDoc.get_config()["http_methods"]["delete_index"]["policies"]
        assert policies["auth"]["permissions"] == ["admin"]

    @pytest.mark.asyncio
    async def test_delete_index_refuses_a_tenant_model(self):
        backend = MagicMock(spec=VectorBackend)
        ctx = _context(
            owner="TenantVectorDoc",
            method_name="delete_index",
            http_method="DELETE",
        )

        with Vectors.use(backend):
            with pytest.raises(VectorError, match="tenant scoped"):
                await TenantVectorDoc.delete_index(ctx)

        backend.delete_index.assert_not_called()

    @pytest.mark.asyncio
    async def test_reindex_refuses_a_tenant_model_without_a_tenant_context(self):
        backend = MagicMock(spec=VectorBackend)
        ctx = _context(
            owner="TenantVectorDoc",
            method_name="reindex",
            http_method="POST",
        )

        with Vectors.use(backend):
            with pytest.raises(VectorError, match="tenant"):
                await TenantVectorDoc.reindex(ctx)

        backend.delete_index.assert_not_called()
        backend.create_index.assert_not_called()


# ---------------------------------------------------------------------------
# Resolver edge cases
# ---------------------------------------------------------------------------


class TestVectorModelResolver:
    def setup_method(self):
        Vectors.clear()

    def teardown_method(self):
        Vectors.clear()

    @pytest.mark.asyncio
    async def test_resolve_via_handler_globals(self):
        """RouteSpec with handler set should resolve from __globals__."""
        backend = FakeSearchBackend()
        handler = VectorDoc.search
        ctx = _context(
            method_name="search",
            http_method="GET",
            handler=handler,
        )

        with Vectors.use(backend):
            results = await VectorDoc.search(ctx, query_vector=[0.1, 0.2])

        assert len(results) == 2

    @pytest.mark.asyncio
    async def test_resolve_via_sys_modules(self):
        """RouteSpec without handler should resolve via sys.modules scan."""
        backend = FakeSearchBackend()
        ctx = _context(method_name="search", http_method="GET")

        with Vectors.use(backend):
            results = await VectorDoc.search(ctx, query_vector=[0.1, 0.2])

        assert len(results) == 2

    def test_resolve_uses_stable_module_snapshot(self):
        from stackemic.vectors.endpoints import _resolve_vector_model

        owner = "SnapshotVectorDoc"
        candidate = type(
            owner,
            (VectorModel,),
            {
                "__module__": __name__,
                "__tablename__": "snapshot_vector_docs",
                "__annotations__": {"emb": Vector[128]},
            },
        )
        mutating_module = ModuleType("stackemic_test_mutating_module")

        def mutate_modules(name: str):
            sys.modules["stackemic_test_inserted_module"] = ModuleType(
                "stackemic_test_inserted_module"
            )
            raise AttributeError(name)

        mutating_module.__getattr__ = mutate_modules
        target_module = ModuleType("stackemic_test_vector_target")
        setattr(target_module, owner, candidate)
        sys.modules[mutating_module.__name__] = mutating_module
        sys.modules[target_module.__name__] = target_module
        try:
            assert _resolve_vector_model(_context(owner=owner)) is candidate
        finally:
            sys.modules.pop(mutating_module.__name__, None)
            sys.modules.pop(target_module.__name__, None)
            sys.modules.pop("stackemic_test_inserted_module", None)
