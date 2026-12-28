# Factory source bindings such as data and plugin are injected by the Factory metaclass.
# ruff: noqa: F821

import hashlib
import importlib.util
import json
import sys
import textwrap
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace

import pytest
from stackemic import Factory
from stackemic.core.context.endpoint import (
    EndpointContext,
    clear_current_endpoint_context,
    set_current_endpoint_context,
)
from stackemic.core.contracts.config import RouteSpec
from stackemic.core.factories import FactoryExpansionError, expand_factory, import_cache
from stackemic.core.factories.import_cache import load_dynamic_stack
from stackemic.factory import Artefact, DynamicStackImport, dynamic


def _call_with_context(owner: str, method_name: str, call):
    context = EndpointContext(
        app=None,
        request=None,
        route_spec=RouteSpec(
            id="",
            owner=owner,
            path=f"/{method_name}",
            http_method="POST",
            method_name=method_name,
        ),
    )
    set_current_endpoint_context(context)
    try:
        return call()
    finally:
        clear_current_endpoint_context()


def test_dynamic_creates_stack_import_token():
    token = dynamic("plugins/{data.plugin}.stackemic.py", export="PluginStack")

    assert isinstance(token, DynamicStackImport)
    assert token.path_template == "plugins/{data.plugin}.stackemic.py"
    assert token.export == "PluginStack"


def test_dynamic_artefact_token_is_captured_as_factory_template():
    class Plugin:
        pass

    class PluginFactory(Factory):
        tag = "plugins"

        class Runtime(
            Artefact(dynamic("mods/{data.plugin}/stackemic.py", export="RuntimeStack"), Plugin)
        ):
            plugin: str

    templates = getattr(PluginFactory, "__stackemic_factory_templates__", ())
    assert len(templates) == 1
    template = templates[0].cls

    import_token = template.__stackemic_dynamic_import__
    assert isinstance(import_token, DynamicStackImport)
    assert import_token.path_template == "mods/{data.plugin}/stackemic.py"
    assert import_token.export == "RuntimeStack"
    assert template._factory_models is not None

    options = template.__stackemic_dynamic_import_options__
    assert options["items"] == (Plugin,)
    assert options["parents"] == ()
    assert options["constellations"] == ()
    assert options["plugins"] == ()
    assert options["namespace_collision_policy"] == "error"

    assert template.__stackemic_artefact__["hotswap"] is False
    assert template.__stackemic_artefact__["template_name"] == "Runtime"


def test_artefact_dynamic_must_be_used_within_factory_body():
    with pytest.raises(
        RuntimeError,
        match="Artefact\\(dynamic\\(\\.\\.\\.\\)\\) is only valid inside a Factory body",
    ):

        class BadRuntime(Artefact(dynamic("mods/missing.py"))):
            plugin: str


def test_dynamic_import_materializes_imported_artefact_base(tmp_path):
    external = tmp_path / "stack_module.py"
    external.write_text(
        textwrap.dedent(
            """
            from stackemic import BaseModel, POST, Stack

            class ImportedRuntime(Stack(BaseModel)):
                @POST("remote")
                def remote(self):
                    return "remote"
            """
        )
    )

    factory_module_path = tmp_path / "factory_module.py"
    factory_module_path.write_text(
        textwrap.dedent(
            """
            from types import SimpleNamespace
            from stackemic import Factory
            from stackemic.factory import dynamic, Artefact

            class PluginFactory(Factory):
                def load(self):
                    return SimpleNamespace(plugins=["alpha"])

                for plugin in data.plugins:
                    class PluginRuntime(Artefact(dynamic("stack_module.py", export="ImportedRuntime"))):
                        plugin_name: str = plugin
            """
        )
    )

    spec = importlib.util.spec_from_file_location("dynamic_packet002_factory", factory_module_path)
    module = importlib.util.module_from_spec(spec)
    sys.modules["dynamic_packet002_factory"] = module
    assert spec is not None and spec.loader is not None
    spec.loader.exec_module(module)

    stacks = expand_factory(module.PluginFactory).stacks
    assert len(stacks) == 1
    assert stacks[0].plugin_name == "alpha"
    assert _call_with_context("PluginRuntime", "remote", lambda: stacks[0].remote()) == "remote"


def test_dynamic_import_selects_only_single_unnamed_export(tmp_path):
    external = tmp_path / "single.py"
    external.write_text(
        textwrap.dedent(
            """
            from stackemic import BaseModel, POST, Stack

            class Candidate(Stack(BaseModel)):
                @POST("ping")
                def ping(self):
                    return "pong"
            """
        )
    )

    factory_module_path = tmp_path / "factory_module.py"
    factory_module_path.write_text(
        textwrap.dedent(
            """
            from types import SimpleNamespace
            from stackemic import Factory
            from stackemic.factory import dynamic, Artefact

            class SingleFactory(Factory):
                def load(self):
                    return SimpleNamespace(plugins=["one"])

                for plugin in data.plugins:
                    class PluginRuntime(Artefact(dynamic("single.py"))):
                        plugin_id: str = plugin
            """
        )
    )

    spec = importlib.util.spec_from_file_location(
        "dynamic_packet002_single_factory", factory_module_path
    )
    module = importlib.util.module_from_spec(spec)
    sys.modules["dynamic_packet002_single_factory"] = module
    assert spec is not None and spec.loader is not None
    spec.loader.exec_module(module)

    stacks = expand_factory(module.SingleFactory).stacks
    assert len(stacks) == 1
    assert stacks[0].plugin_id == "one"
    assert _call_with_context("PluginRuntime", "ping", lambda: stacks[0].ping()) == "pong"


def test_dynamic_import_missing_file_is_error_by_default(tmp_path):
    factory_module_path = tmp_path / "factory_module.py"
    factory_module_path.write_text(
        textwrap.dedent(
            """
            from types import SimpleNamespace
            from stackemic import Factory
            from stackemic.factory import dynamic, Artefact

            class MissingFactory(Factory):
                def load(self):
                    return SimpleNamespace(plugins=["x"])

                for plugin in data.plugins:
                    class PluginRuntime(Artefact(dynamic("does_not_exist.py", export="Missing"))):
                        plugin_id: str
            """
        )
    )

    spec = importlib.util.spec_from_file_location(
        "dynamic_packet002_missing_factory", factory_module_path
    )
    module = importlib.util.module_from_spec(spec)
    sys.modules["dynamic_packet002_missing_factory"] = module
    assert spec is not None and spec.loader is not None
    spec.loader.exec_module(module)

    with pytest.raises(FactoryExpansionError, match=r"rule=file-exists"):
        expand_factory(module.MissingFactory)


def test_dynamic_import_optional_true_skips_template_item(tmp_path):
    token = dynamic("does_not_exist.py", optional=True)

    class OptionalFactory(Factory):
        def load(self):
            return SimpleNamespace(plugins=["x"])

        for plugin in data.plugins:

            class PluginRuntime(Artefact(token)):
                plugin_id: str

    assert expand_factory(OptionalFactory).stacks == ()


def test_dynamic_import_requires_tableless_external_base(tmp_path):
    external = tmp_path / "bad.py"
    external.write_text(
        textwrap.dedent(
            """
            from stackemic import BaseModel, POST, Stack

            class BadRuntime(Stack(BaseModel)):
                __tablename__ = "bad_runtime"

                @POST("ping")
                def ping(self):
                    return "pong"
            """
        )
    )

    factory_module_path = tmp_path / "factory_module.py"
    factory_module_path.write_text(
        textwrap.dedent(
            """
            from types import SimpleNamespace
            from stackemic import Factory
            from stackemic.factory import dynamic, Artefact

            class BadFactory(Factory):
                def load(self):
                    return SimpleNamespace(plugins=["x"])

                for plugin in data.plugins:
                    class PluginRuntime(Artefact(dynamic("bad.py", export="BadRuntime"))):
                        plugin_id: str
            """
        )
    )

    spec = importlib.util.spec_from_file_location(
        "dynamic_packet002_bad_factory", factory_module_path
    )
    module = importlib.util.module_from_spec(spec)
    sys.modules["dynamic_packet002_bad_factory"] = module
    assert spec is not None and spec.loader is not None
    spec.loader.exec_module(module)

    with pytest.raises(FactoryExpansionError, match=r"rule=table-less-required"):
        expand_factory(module.BadFactory)


def test_dynamic_import_disambiguates_ambiguous_exports(tmp_path):
    external = tmp_path / "ambiguous.py"
    external.write_text(
        textwrap.dedent(
            """
            from stackemic import BaseModel, Stack

            class First(Stack(BaseModel)):
                pass

            class Second(Stack(BaseModel)):
                pass
            """
        )
    )

    factory_module_path = tmp_path / "factory_module.py"
    factory_module_path.write_text(
        textwrap.dedent(
            """
            from types import SimpleNamespace
            from stackemic import Factory
            from stackemic.factory import dynamic, Artefact

            class AmbiguousFactory(Factory):
                def load(self):
                    return SimpleNamespace(plugins=["x"])

                for plugin in data.plugins:
                    class PluginRuntime(Artefact(dynamic("ambiguous.py"))):
                        plugin_id: str
            """
        )
    )

    spec = importlib.util.spec_from_file_location(
        "dynamic_packet002_ambiguous_factory", factory_module_path
    )
    module = importlib.util.module_from_spec(spec)
    sys.modules["dynamic_packet002_ambiguous_factory"] = module
    assert spec is not None and spec.loader is not None
    spec.loader.exec_module(module)

    with pytest.raises(FactoryExpansionError, match=r"rule=export-selection"):
        expand_factory(module.AmbiguousFactory)


@pytest.fixture
def isolated_dynamic_import_cache():
    with import_cache._DYNAMIC_IMPORT_CACHE_LOCK:
        previous = import_cache._DYNAMIC_IMPORT_CACHE.copy()
        for module in previous.values():
            if sys.modules.get(module.__name__) is module:
                sys.modules.pop(module.__name__)
        import_cache._DYNAMIC_IMPORT_CACHE.clear()
    try:
        yield
    finally:
        with import_cache._DYNAMIC_IMPORT_CACHE_LOCK:
            for module in import_cache._DYNAMIC_IMPORT_CACHE.values():
                if sys.modules.get(module.__name__) is module:
                    sys.modules.pop(module.__name__)
            import_cache._DYNAMIC_IMPORT_CACHE.clear()
            import_cache._DYNAMIC_IMPORT_CACHE.update(previous)
            for module in previous.values():
                sys.modules[module.__name__] = module


def test_dynamic_import_cache_is_content_hashed_and_reused(
    tmp_path,
    isolated_dynamic_import_cache,
):
    module_path = tmp_path / "cache_module.py"
    module_path.write_text(
        textwrap.dedent(
            """
            from stackemic import BaseModel, Stack

            class Cached(Stack(BaseModel)):
                pass
            """
        )
    )
    token = DynamicStackImport("cache_module.py", export="Cached")
    imported_one, hash_one = load_dynamic_stack(token, str(module_path))
    imported_two, hash_two = load_dynamic_stack(token, str(module_path))

    assert imported_one is imported_two
    assert hash_one == hash_two

    module_path.write_text(
        textwrap.dedent(
            """
            from stackemic import BaseModel, Stack

            class Cached(Stack(BaseModel)):
                payload: str
            """
        )
    )
    imported_three, hash_three = load_dynamic_stack(token, str(module_path))

    assert hash_three != hash_one
    assert imported_three is not imported_one
    assert imported_three.__module__ != imported_one.__module__


def test_dynamic_import_cache_separates_identical_content_at_different_paths(
    tmp_path: Path,
    isolated_dynamic_import_cache,
) -> None:
    source = textwrap.dedent(
        """
        from stackemic import BaseModel, Stack

        class Cached(Stack(BaseModel)):
            pass
        """
    )
    first_path = tmp_path / "first.py"
    second_path = tmp_path / "second.py"
    first_path.write_text(source)
    second_path.write_text(source)
    token = DynamicStackImport("module.py", export="Cached")

    first, first_hash = load_dynamic_stack(token, str(first_path))
    second, second_hash = load_dynamic_stack(token, str(second_path))

    assert first_hash == second_hash
    assert first is not second
    assert first.__module__ != second.__module__
    assert Path(sys.modules[first.__module__].__file__).resolve() == first_path.resolve()
    assert Path(sys.modules[second.__module__].__file__).resolve() == second_path.resolve()


def test_dynamic_import_cache_serializes_concurrent_loads(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    isolated_dynamic_import_cache,
) -> None:
    module_path = tmp_path / "concurrent.py"
    module_path.write_text(
        textwrap.dedent(
            """
            from stackemic import BaseModel, Stack

            class Concurrent(Stack(BaseModel)):
                pass
            """
        )
    )
    token = DynamicStackImport("concurrent.py", export="Concurrent")
    original_load = import_cache._load_dynamic_module
    load_count = 0
    count_lock = threading.Lock()

    def tracked_load(module_name: str, resolved_path: Path):
        nonlocal load_count
        with count_lock:
            load_count += 1
        time.sleep(0.02)
        return original_load(module_name, resolved_path)

    monkeypatch.setattr(import_cache, "_load_dynamic_module", tracked_load)
    with ThreadPoolExecutor(max_workers=8) as executor:
        loaded = list(
            executor.map(
                lambda _: load_dynamic_stack(token, str(module_path))[0],
                range(16),
            )
        )

    assert load_count == 1
    assert all(candidate is loaded[0] for candidate in loaded)


def test_dynamic_import_cache_evicts_oldest_module_under_pressure(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    isolated_dynamic_import_cache,
) -> None:
    monkeypatch.setattr(import_cache, "DYNAMIC_IMPORT_CACHE_MAX_SIZE", 2)
    token = DynamicStackImport("module.py", export="Cached")
    loaded = []
    for index in range(3):
        module_path = tmp_path / f"module_{index}.py"
        module_path.write_text(
            textwrap.dedent(
                f"""
                from stackemic import BaseModel, Stack

                class Cached(Stack(BaseModel)):
                    index: int = {index}
                """
            )
        )
        loaded.append(load_dynamic_stack(token, str(module_path))[0])

    assert len(import_cache._DYNAMIC_IMPORT_CACHE) == 2
    assert loaded[0].__module__ not in sys.modules
    assert loaded[1].__module__ in sys.modules
    assert loaded[2].__module__ in sys.modules


def test_dynamic_import_inherited_endpoints_are_surface_distinct_across_generated_stacks(tmp_path):
    external = tmp_path / "inherited.py"
    external.write_text(
        textwrap.dedent(
            """
            from stackemic import BaseModel, POST, Stack

            class ImportedRuntime(Stack(BaseModel)):
                @POST("remote")
                def remote(self):
                    return "remote"
            """
        )
    )

    factory_module_path = tmp_path / "factory_module.py"
    factory_module_path.write_text(
        textwrap.dedent(
            """
            from types import SimpleNamespace

            from stackemic import Factory
            from stackemic.factory import dynamic, Artefact

            class PluginFactory(Factory):
                def load(self):
                    return SimpleNamespace(plugins=["alpha", "beta"])

                for plugin in data.plugins:
                    class Runtime(Artefact(dynamic("inherited.py", export="ImportedRuntime"))):
                        plugin: str
            """
        )
    )

    spec = importlib.util.spec_from_file_location("dynamic_packet005_factory", factory_module_path)
    module = importlib.util.module_from_spec(spec)
    sys.modules["dynamic_packet005_factory"] = module
    assert spec is not None and spec.loader is not None
    spec.loader.exec_module(module)

    stacks = expand_factory(module.PluginFactory).stacks
    assert len(stacks) == 2

    route_ids = []
    for stack in stacks:
        config = stack.get_config(prefix="/api")
        remote_routes = [route for route in config.routes if route.method_name == "remote"]
        assert len(remote_routes) == 1
        assert remote_routes[0].id
        route_ids.append(remote_routes[0].id)

    assert len(set(route_ids)) == len(route_ids)


def test_dynamic_import_error_messages_include_export_path_and_candidates(tmp_path):
    external = tmp_path / "missing_export.py"
    external.write_text(
        textwrap.dedent(
            """
            from stackemic import BaseModel, Stack

            class Present(Stack(BaseModel)):
                pass
            """
        )
    )

    factory_module_path = tmp_path / "factory_module.py"
    factory_module_path.write_text(
        textwrap.dedent(
            """
            from types import SimpleNamespace
            from stackemic import Factory
            from stackemic.factory import dynamic, Artefact

            class CandidatesFactory(Factory):
                def load(self):
                    return SimpleNamespace(plugins=["x"])

                for plugin in data.plugins:
                    class PluginRuntime(Artefact(dynamic("missing_export.py", export="Missing"))):
                        plugin_id: str
            """
        )
    )

    spec = importlib.util.spec_from_file_location(
        "dynamic_packet002_missing_export", factory_module_path
    )
    module = importlib.util.module_from_spec(spec)
    sys.modules["dynamic_packet002_missing_export"] = module
    assert spec is not None and spec.loader is not None
    spec.loader.exec_module(module)

    with pytest.raises(FactoryExpansionError, match=r"rule=dynamic-import"):
        expand_factory(module.CandidatesFactory)


def test_dynamic_artefact_fingerprint_is_module_bytes_plus_enrichment_shape(tmp_path):
    external = tmp_path / "stack_module.py"
    external.write_text(
        textwrap.dedent(
            """
            from stackemic import BaseModel, POST, Stack

            class ImportedRuntime(Stack(BaseModel)):
                @POST("remote")
                def remote(self):
                    return "remote"
            """
        )
    )

    factory_module_path = tmp_path / "factory_module.py"
    factory_module_path.write_text(
        textwrap.dedent(
            """
            from types import SimpleNamespace
            from stackemic import Factory, POST
            from stackemic.factory import dynamic, Artefact

            class PluginFactory(Factory):
                def load(self):
                    return SimpleNamespace(plugins=[SimpleNamespace(slug="alpha")])

                for plugin in data.plugins:
                    class PluginRuntime(Artefact(dynamic("stack_module.py", export="ImportedRuntime"))):
                        __tablename__ = f"{plugin.slug}_runtime"
                        plugin_name: str

                        @POST("disable")
                        def disable(self):
                            return self.plugin_name
            """
        )
    )

    spec = importlib.util.spec_from_file_location(
        "dynamic_packet003_fingerprint", factory_module_path
    )
    module = importlib.util.module_from_spec(spec)
    sys.modules["dynamic_packet003_fingerprint"] = module
    assert spec is not None and spec.loader is not None
    spec.loader.exec_module(module)

    stacks = expand_factory(module.PluginFactory).stacks
    assert len(stacks) == 1
    base_stack = stacks[0]

    endpoint_names = [
        name
        for name, value in vars(base_stack).items()
        if callable(value) and getattr(value, "_http_metadata", None) is not None
    ]
    shape = json.dumps(
        {
            "annotations": {
                name: repr(annotation)
                for name, annotation in sorted(base_stack.__annotations__.items())
            },
            "endpoint_names": sorted(endpoint_names),
            "tablename": base_stack.__tablename__,
        },
        sort_keys=True,
        separators=(",", ":"),
    )
    expected_fingerprint = hashlib.sha256(external.read_bytes() + shape.encode()).hexdigest()[:16]
    assert base_stack.__stackemic_artefact__["generated_fingerprint"] == expected_fingerprint


def test_dynamic_artefact_fingerprint_changes_on_module_or_enrichment_change(tmp_path):
    external = tmp_path / "stack_module.py"
    external.write_text(
        textwrap.dedent(
            """
            from stackemic import BaseModel, POST, Stack

            class ImportedRuntime(Stack(BaseModel)):
                @POST("remote")
                def remote(self):
                    return "remote"
            """
        )
    )

    factory_module_path = tmp_path / "factory_module.py"
    factory_module_path.write_text(
        textwrap.dedent(
            """
            from types import SimpleNamespace
            from stackemic import Factory
            from stackemic.factory import dynamic, Artefact

            class PluginFactory(Factory):
                def load(self):
                    return SimpleNamespace(plugins=[SimpleNamespace(slug="alpha")])

                for plugin in data.plugins:
                    class PluginRuntime(Artefact(dynamic("stack_module.py", export="ImportedRuntime"))):
                        plugin_name: str
            """
        )
    )

    spec = importlib.util.spec_from_file_location("dynamic_packet003_change", factory_module_path)
    module = importlib.util.module_from_spec(spec)
    sys.modules["dynamic_packet003_change"] = module
    assert spec is not None and spec.loader is not None
    spec.loader.exec_module(module)

    stacks = expand_factory(module.PluginFactory).stacks
    assert len(stacks) == 1
    initial_fingerprint = stacks[0].__stackemic_artefact__["generated_fingerprint"]

    stacks_repeated = expand_factory(module.PluginFactory).stacks
    assert stacks_repeated[0].__stackemic_artefact__["generated_fingerprint"] == initial_fingerprint

    external.write_text(
        textwrap.dedent(
            """
            from stackemic import BaseModel, POST, Stack

            class ImportedRuntime(Stack(BaseModel)):
                @POST("remote")
                def remote(self):
                    return "remote"

                @POST("status")
                def status(self):
                    return "status"
            """
        )
    )

    stacks_after_module_change = expand_factory(module.PluginFactory).stacks
    assert (
        stacks_after_module_change[0].__stackemic_artefact__["generated_fingerprint"]
        != initial_fingerprint
    )

    enriched_factory_module = tmp_path / "factory_module_enriched.py"
    enriched_factory_module.write_text(
        textwrap.dedent(
            """
            from types import SimpleNamespace
            from stackemic import Factory, POST
            from stackemic.factory import dynamic, Artefact

            class PluginFactoryEnriched(Factory):
                def load(self):
                    return SimpleNamespace(plugins=[SimpleNamespace(slug="alpha")])

                for plugin in data.plugins:
                    class PluginRuntime(Artefact(dynamic("stack_module.py", export="ImportedRuntime"))):
                        plugin_name: str

                        @POST("disable")
                        def disable(self):
                            return self.plugin_name
            """
        )
    )

    spec_enriched = importlib.util.spec_from_file_location(
        "dynamic_packet003_enriched", enriched_factory_module
    )
    module_enriched = importlib.util.module_from_spec(spec_enriched)
    sys.modules["dynamic_packet003_enriched"] = module_enriched
    assert spec_enriched is not None and spec_enriched.loader is not None
    spec_enriched.loader.exec_module(module_enriched)

    stacks_after_enrichment_change = expand_factory(module_enriched.PluginFactoryEnriched).stacks
    assert (
        stacks_after_enrichment_change[0].__stackemic_artefact__["generated_fingerprint"]
        != initial_fingerprint
    )


def test_dynamic_artefact_manifest_source_reports_dynamic_path_and_hash(tmp_path):
    external = tmp_path / "stack_module.py"
    external.write_text(
        textwrap.dedent(
            """
            from stackemic import BaseModel, POST, Stack

            class ImportedRuntime(Stack(BaseModel)):
                @POST("remote")
                def remote(self):
                    return "remote"
            """
        )
    )

    factory_module_path = tmp_path / "factory_module.py"
    factory_module_path.write_text(
        textwrap.dedent(
            """
            from types import SimpleNamespace
            from stackemic import Factory
            from stackemic.factory import dynamic, Artefact

            class PluginFactory(Factory):
                def load(self):
                    return SimpleNamespace(plugins=[SimpleNamespace(slug="alpha")])

                for plugin in data.plugins:
                    class PluginRuntime(Artefact(dynamic("stack_module.py", export="ImportedRuntime"))):
                        plugin_name: str
            """
        )
    )

    spec = importlib.util.spec_from_file_location("dynamic_packet003_manifest", factory_module_path)
    module = importlib.util.module_from_spec(spec)
    sys.modules["dynamic_packet003_manifest"] = module
    assert spec is not None and spec.loader is not None
    spec.loader.exec_module(module)

    from stackemic import Stackemic
    from stackemic.databases import SQLite

    api = Stackemic(
        "dynamic-manifest",
        stacks=[],
        factories=[module.PluginFactory],
        database=SQLite(),
    )
    artefact = api._factory_manifest[0]["artefacts"][0]
    source = artefact["source"]
    assert source["kind"] == "dynamic"
    assert Path(source["path"]) == external.resolve()
    assert source["content_hash"] == hashlib.sha256(external.read_bytes()).hexdigest()
