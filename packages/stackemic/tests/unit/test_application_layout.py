"""Layout contract of installed Stackemic applications.

Application code lives in flat modules next to ``app.py``. The wheel ships every
root module into the private payload, and the loader and the installer reject a
layout that an installed wheel cannot reproduce.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
from stackemic.runtime.application_service import file_exports
from stackemic.runtime.application_service.file_exports import (
    APPLICATION_EXPORT_VALUE,
    application_payload_key,
    load_application_export,
)
from stackemic.runtime.application_service.layout import (
    ApplicationLayoutError,
    application_root_modules,
    require_application_layout,
)


def _write(root: Path, files: dict[str, str]) -> Path:
    for relative, body in files.items():
        path = root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(body, encoding="utf-8")
    return root


# --- root module set -----------------------------------------------------------


def test_root_modules_are_the_flat_python_files_of_the_root(tmp_path: Path) -> None:
    _write(
        tmp_path,
        {
            "app.py": "",
            "cli.py": "",
            "settings.py": "",
            "not-a-module.py": "",
            "domain/__init__.py": "",
            "notes.txt": "",
        },
    )

    assert application_root_modules(tmp_path) == frozenset({"app", "cli", "settings"})


# --- flat layout check ---------------------------------------------------------


def test_flat_application_with_sibling_modules_is_accepted(tmp_path: Path) -> None:
    _write(
        tmp_path,
        {
            "app.py": "import os\nfrom settings import KEY\nfrom stackemic import Stackemic\n",
            "settings.py": "import reporting\nKEY = 1\n",
            "reporting.py": "",
            "frontend/index.html": "",
        },
    )

    require_application_layout(tmp_path)


def test_folder_package_imported_by_the_application_is_rejected(tmp_path: Path) -> None:
    _write(
        tmp_path,
        {
            "app.py": "from domain.models import Task\n",
            "domain/__init__.py": "",
            "domain/models.py": "Task = object\n",
        },
    )

    with pytest.raises(ApplicationLayoutError) as raised:
        require_application_layout(tmp_path)

    message = str(raised.value)
    assert "'app.py' imports 'domain'" in message
    assert "folder" in message
    assert "domain.py" in message


def test_namespace_folder_imported_lazily_by_a_sibling_is_rejected(tmp_path: Path) -> None:
    _write(
        tmp_path,
        {
            "app.py": "import helpers\n",
            "helpers.py": "def load():\n    import src.shop.models\n",
            "src/shop/models.py": "",
        },
    )

    with pytest.raises(ApplicationLayoutError, match="'helpers.py' imports 'src'"):
        require_application_layout(tmp_path)


def test_root_module_missing_from_the_shipped_set_is_rejected(tmp_path: Path) -> None:
    _write(tmp_path, {"app.py": "import settings\n", "settings.py": ""})

    with pytest.raises(ApplicationLayoutError) as raised:
        require_application_layout(tmp_path, shipped={"app"})

    assert "'app.py' imports root module 'settings.py'" in str(raised.value)
    assert "does not ship" in str(raised.value)


def test_unshipped_root_module_that_nothing_imports_is_accepted(tmp_path: Path) -> None:
    _write(tmp_path, {"app.py": "", "conftest.py": "import domain\n", "domain/__init__.py": ""})

    require_application_layout(tmp_path, shipped={"app"})


def test_relative_imports_and_unparsable_modules_are_left_to_python(tmp_path: Path) -> None:
    _write(
        tmp_path,
        {
            "app.py": "from . import domain\n",
            "broken.py": "import domain\ndef (:\n",
            "domain/__init__.py": "",
        },
    )

    require_application_layout(tmp_path)


# --- src layout ------------------------------------------------------------------


_SRC_PACKAGE = {
    "app.py": "from shop_pkg.core import api\n",
    "src/shop_pkg/__init__.py": "",
    "src/shop_pkg/core.py": "api = 'src'\n",
}


def test_root_interface_that_imports_a_src_package_is_rejected(tmp_path: Path) -> None:
    _write(tmp_path, _SRC_PACKAGE)

    with pytest.raises(
        ApplicationLayoutError, match=r"move app.py, cli.py and mcp.py into src/shop_pkg/"
    ):
        require_application_layout(tmp_path)


def test_editable_loader_rejects_root_app_that_imports_a_src_package(
    tmp_path: Path, private_modules, monkeypatch: pytest.MonkeyPatch
) -> None:
    _write(tmp_path, _SRC_PACKAGE)
    monkeypatch.syspath_prepend(str(tmp_path / "src"))

    with pytest.raises(ApplicationLayoutError, match="'shop_pkg.app:api'"):
        load_application_export(
            SimpleNamespace(
                name="shop", value=APPLICATION_EXPORT_VALUE, dist=_EditableDistribution(tmp_path)
            )
        )


# --- loader ----------------------------------------------------------------------


class _EditableDistribution:
    def __init__(self, root: Path) -> None:
        self.root = root
        self.metadata = {"Name": "shop"}
        self.version = "1.0.0"
        self._path = root / "shop-1.0.dist-info"

    def locate_file(self, relative: object) -> Path:
        return self.root / str(relative)

    def read_text(self, filename: str) -> str | None:
        if filename == "direct_url.json":
            return json.dumps({"dir_info": {"editable": True}, "url": self.root.as_uri()})
        return None


@pytest.fixture()
def private_modules():
    before = set(sys.modules)
    yield
    for name in set(sys.modules) - before:
        sys.modules.pop(name, None)


def test_editable_loader_rejects_folder_package_before_it_runs_the_app(
    tmp_path: Path, private_modules
) -> None:
    executed = tmp_path / "executed.txt"
    _write(
        tmp_path,
        {
            "app.py": (
                "from pathlib import Path\n"
                f"Path({str(executed)!r}).write_text('yes')\n"
                "from domain import api\n"
            ),
            "domain/__init__.py": "api = object()\n",
        },
    )

    with pytest.raises(ApplicationLayoutError, match="'app.py' imports 'domain'"):
        load_application_export(
            SimpleNamespace(
                name="shop", value=APPLICATION_EXPORT_VALUE, dist=_EditableDistribution(tmp_path)
            )
        )

    assert not executed.exists()
    assert "domain" not in sys.modules


def test_editable_loader_accepts_flat_sibling_modules(tmp_path: Path, private_modules) -> None:
    _write(tmp_path, {"app.py": "from settings import api\n", "settings.py": "api = 'flat'\n"})

    exported = load_application_export(
        SimpleNamespace(
            name="shop", value=APPLICATION_EXPORT_VALUE, dist=_EditableDistribution(tmp_path)
        )
    )

    assert exported == "flat"


# --- installer -------------------------------------------------------------------


def _plan(*modules: str) -> SimpleNamespace:
    prefix = f"{file_exports.PAYLOAD_DIRECTORY}/{application_payload_key('shop', 'shop')}/"
    return SimpleNamespace(
        distribution="shop",
        application="shop",
        payload_hashes=tuple((f"{prefix}{module}.py", "0" * 64) for module in modules),
    )


def test_installer_accepts_payload_that_ships_every_imported_root_module(tmp_path: Path) -> None:
    from stackemic.tooling.toolbox.install import require_project_payload_layout

    _write(tmp_path, {"app.py": "import settings\n", "settings.py": ""})

    require_project_payload_layout(tmp_path, _plan("app", "settings"))


def test_installer_rejects_payload_without_an_imported_root_module(tmp_path: Path) -> None:
    from stackemic.tooling.toolbox.install import require_project_payload_layout

    _write(tmp_path, {"app.py": "import settings\n", "settings.py": ""})

    with pytest.raises(ApplicationLayoutError, match="root module 'settings.py'"):
        require_project_payload_layout(tmp_path, _plan("app"))


def test_installer_rejects_project_with_an_imported_folder_package(tmp_path: Path) -> None:
    from stackemic.tooling.toolbox.install import require_project_payload_layout

    _write(tmp_path, {"app.py": "import domain\n", "domain/__init__.py": ""})

    with pytest.raises(ApplicationLayoutError, match="'app.py' imports 'domain'"):
        require_project_payload_layout(tmp_path, _plan("app"))


def test_installer_rejects_root_interface_that_imports_a_src_package(tmp_path: Path) -> None:
    from stackemic.tooling.toolbox.install import require_project_payload_layout

    _write(tmp_path, _SRC_PACKAGE)

    with pytest.raises(ApplicationLayoutError, match=r"src/shop_pkg/"):
        require_project_payload_layout(tmp_path, _plan("app"))
