"""Package ``__init__`` modules export lazily and import in any order."""

from __future__ import annotations

import importlib
import subprocess
import sys

import pytest

_LAZY_PACKAGES = (
    "stackemic",
    "stackemic.adapters",
    "stackemic.adapters.sdk",
    "stackemic.core",
    "stackemic.core.factories",
    "stackemic.databases",
    "stackemic.adapters.fastmcp",
    "stackemic.runtime.application_service",
    "stackemic.tooling.migrations",
)


@pytest.mark.parametrize("package_name", _LAZY_PACKAGES)
def test_every_public_name_resolves_and_is_listed(package_name: str) -> None:
    package = importlib.import_module(package_name)

    for name in package.__all__:
        assert getattr(package, name) is not None, name
    assert set(package.__all__) <= set(dir(package))


@pytest.mark.parametrize("package_name", _LAZY_PACKAGES)
def test_unknown_public_name_raises_attribute_error(package_name: str) -> None:
    package = importlib.import_module(package_name)

    with pytest.raises(AttributeError, match="no_such_export"):
        package.no_such_export  # noqa: B018


def test_lease_names_resolve_lazily_to_the_lease_package() -> None:
    import stackemic
    from stackemic.runtime import leases

    for name in ("Lease", "LeaseLost", "LeaseRefused", "LeaseUnavailable", "LeaseView"):
        assert getattr(stackemic, name) is getattr(leases, name)
        assert stackemic._EXPORTS[name] == f".runtime.leases:{name}"


def test_model_aliases_resolve_to_base_model() -> None:
    import stackemic

    assert stackemic.Model is stackemic.BaseModel
    assert stackemic.StackemicModel is stackemic.BaseModel


@pytest.mark.parametrize(
    "first_import",
    [
        "from stackemic import GET, BaseModel, Stack, Stackemic",
        "import stackemic.core.stacks.artefact",
        "import stackemic.core.factories.expand",
        "import stackemic.core.models.decorators",
        "from stackemic.core import Session",
        "import stackemic.runtime.stackemic",
        "import stackemic.tooling.testing.helpers",
    ],
)
def test_first_import_in_fresh_interpreter_succeeds(first_import: str) -> None:
    completed = subprocess.run(
        [sys.executable, "-c", first_import],
        capture_output=True,
        text=True,
    )

    assert completed.returncode == 0, completed.stderr


def test_importing_package_does_not_load_orm() -> None:
    completed = subprocess.run(
        [
            sys.executable,
            "-c",
            "import sys, stackemic, stackemic.core, stackemic.databases, stackemic.adapters.sdk;"
            "print('sqlalchemy' in sys.modules)",
        ],
        capture_output=True,
        text=True,
        check=True,
    )

    assert completed.stdout.strip() == "False"


def _exports_named_like_submodules() -> list[tuple[str, str]]:
    import pkgutil

    collisions = []
    for package_name in _LAZY_PACKAGES:
        package = importlib.import_module(package_name)
        submodules = {module.name for module in pkgutil.iter_modules(package.__path__)}
        for name, target in package._EXPORTS.items():
            # A module export of the submodule itself is the submodule.
            if name in submodules and target != f".{name}":
                collisions.append((package_name, name))
    return collisions


def test_some_export_shares_its_name_with_a_submodule() -> None:
    assert ("stackemic.core.factories", "dynamic") in _exports_named_like_submodules()


@pytest.mark.parametrize(("package_name", "name"), _exports_named_like_submodules())
def test_export_survives_a_direct_import_of_its_namesake_submodule(
    package_name: str, name: str
) -> None:
    # Importing the submodule first binds it on the package; the export must win.
    probe = (
        "import importlib\n"
        f"submodule = importlib.import_module('{package_name}.{name}')\n"
        f"package = importlib.import_module('{package_name}')\n"
        f"value = getattr(package, '{name}')\n"
        f"assert value is getattr(submodule, '{name}'), value\n"
        f"from {package_name} import {name} as imported\n"
        "assert imported is value\n"
    )
    completed = subprocess.run(
        [sys.executable, "-c", probe],
        capture_output=True,
        text=True,
    )

    assert completed.returncode == 0, completed.stderr
