from __future__ import annotations

import ast
from pathlib import Path

from stackemic.runtime.codegen.artifacts import clear_runtime_cache, ensure_runtime_cache
from stackemic.runtime.codegen.artifacts.cache import ensure_runtime_cache as cache_impl
from stackemic.runtime.codegen.artifacts.state import clear_runtime_cache as state_impl


class TestArtifactModuleExports:
    def test_ensure_runtime_cache_is_callable(self):
        assert callable(clear_runtime_cache)
        assert callable(ensure_runtime_cache)

    def test_cache_and_state_modules_are_independent(self):
        from stackemic.runtime.codegen.artifacts import cache, payloads, state, writer
        from stackemic.runtime.devtools import topology

        assert hasattr(payloads, "resolve_base_url")
        assert hasattr(payloads, "model_id")
        assert hasattr(payloads, "build_router_from_config")

        assert hasattr(state, "clear_runtime_cache")
        assert hasattr(state, "is_cache_entry_pending")
        assert hasattr(state, "is_cache_throttled")

        assert hasattr(writer, "write_artifacts")

        assert hasattr(topology, "build_runtime_topology")

        assert hasattr(cache, "ensure_runtime_cache")

    def test_clear_runtime_cache_uses_state_impl(self):
        assert clear_runtime_cache is state_impl

    def test_ensure_runtime_cache_uses_cache_impl(self):
        assert ensure_runtime_cache is cache_impl


class TestArtifactOwnershipBoundaries:
    def test_state_does_not_import_cache(self):
        from stackemic.runtime.codegen.artifacts.state import (
            _RUNTIME_CACHE_LOCK,
            _RUNTIME_CACHE_PENDING,
            _RUNTIME_CACHE_STATE,
        )
        from stackemic.runtime.codegen.artifacts.state import (
            clear_runtime_cache as cls,
        )

        source = Path("packages/stackemic/src/stackemic/runtime/codegen/artifacts/state.py")
        imports = [
            node
            for node in ast.walk(ast.parse(source.read_text(encoding="utf-8")))
            if isinstance(node, (ast.Import, ast.ImportFrom))
        ]

        assert not any(
            isinstance(node, ast.ImportFrom) and node.module == "cache" and node.level > 0
            for node in imports
        )
        assert not any(
            isinstance(node, ast.Import)
            and any(alias.name.endswith(".artifacts.cache") for alias in node.names)
            for node in imports
        )
        assert _RUNTIME_CACHE_LOCK is not None
        assert isinstance(_RUNTIME_CACHE_PENDING, dict)
        assert isinstance(_RUNTIME_CACHE_STATE, dict)
        assert callable(cls)
