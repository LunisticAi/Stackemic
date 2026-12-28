from __future__ import annotations

import inspect
from pathlib import Path


def test_runtime_root_only_contains_the_facade_and_the_shared_runtime_modules() -> None:
    runtime_root = Path(__file__).parents[2] / "src" / "stackemic" / "runtime"
    root_python_files = {path.name for path in runtime_root.glob("*.py")}

    assert root_python_files == {
        "__init__.py",
        "changes.py",
        "network_tasks.py",
        "stackemic.py",
        "state_rows.py",
    }
    assert (runtime_root / "README.md").is_file()


def test_stackemic_imports_from_boot_package() -> None:
    import stackemic.runtime.stackemic as sm

    source = inspect.getsource(sm)
    assert "from stackemic.runtime.boot.app.assembly import" in source
    assert "from stackemic.runtime.boot.app.adapter_outputs import" not in source
    assert "from stackemic.runtime.boot.orchestrator import" in source
    assert "from ..runtime.app.assembly import" not in source
    assert "from ..runtime.bootstrap.app_assembly import" not in source
    assert "from ..runtime.config.options import" not in source
    assert "from stackemic.runtime.core" not in source
    assert "from stackemic.runtime.runtime" not in source
    assert "from stackemic.runtime.databases" not in source
    assert "from ..runtime.boot.execution" not in source
    assert "from ..runtime.boot.sessions" not in source


def test_runtime_root_does_not_expose_legacy_helper_modules() -> None:
    runtime_root = Path(__file__).parents[2] / "src" / "stackemic" / "runtime"

    removed_modules = {
        "adapter_outputs.py",
        "artefact_catalog.py",
        "assembly.py",
        "auth_wiring.py",
        "cors.py",
        "database_config.py",
        "default_plugins.py",
        "devtools.py",
        "factory_resolution.py",
        "health.py",
        "hotswaps.py",
        "internal_errors.py",
        "middleware.py",
        "middleware_normalization.py",
        "options_normalization.py",
        "plugin_normalization.py",
        "registration.py",
        "request_logging.py",
        "runtime_identity.py",
        "runtime_tools.py",
        "schema_startup.py",
        "security_headers.py",
        "seed_wiring.py",
        "seeding.py",
        "session_config.py",
        "session_leases.py",
        "stackemic_initialization.py",
        "watchers.py",
        "factory_refresh.py",
    }

    for module_name in removed_modules:
        assert not (runtime_root / module_name).exists()


def test_boot_assembly_has_all_symbols() -> None:
    from stackemic.runtime.boot.app.assembly import (
        bind_runtime_state,
        build_adapter_context,
        build_config,
        build_lifespan_context,
        build_runtime_bindings,
        build_runtime_executor,
        resolve_runtime_backend,
    )

    assert callable(bind_runtime_state)
    assert callable(build_adapter_context)
    assert callable(build_config)
    assert callable(build_lifespan_context)
    assert callable(build_runtime_bindings)
    assert callable(build_runtime_executor)
    assert callable(resolve_runtime_backend)


def test_boot_adapter_outputs_has_all_symbols() -> None:
    from stackemic.runtime.boot.app.adapter_outputs import (
        attach_adapter_runtime_exports,
        build_adapter_outputs,
    )

    assert callable(attach_adapter_runtime_exports)
    assert callable(build_adapter_outputs)


def test_boot_orchestrator_has_configure() -> None:
    from stackemic.runtime.boot.orchestrator import configure_stackemic_instance

    assert callable(configure_stackemic_instance)


def test_boot_registration_has_register() -> None:
    from stackemic.runtime.boot.app.registration import register_runtime_stacks

    assert callable(register_runtime_stacks)


def test_boot_factory_resolution_has_all_symbols() -> None:
    from stackemic.runtime.boot.app.factory_resolution import (
        expand_factories,
        validate_no_factories_in_stacks,
    )

    assert callable(expand_factories)
    assert callable(validate_no_factories_in_stacks)
