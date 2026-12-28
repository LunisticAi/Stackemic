"""The environment file that ``stackemic mcp setup`` stores for one application."""

from __future__ import annotations

import json
import os
import stat
from pathlib import Path
from typing import Any

import pytest
from stackemic.runtime.application_service import app_registry, environment_file
from stackemic.runtime.application_service import paths as runtime_paths
from stackemic.runtime.application_service import service as service_module
from stackemic.runtime.application_service.service import main as service_main
from stackemic.runtime.application_service.supervision import SupervisorError

from tools.test_runtime_isolation import use_account_runtime_root

_ATTEMPT = "00000000-0000-4000-8000-0000000000cc"
pytestmark = pytest.mark.skipif(os.name == "nt", reason="POSIX ownership and modes")


@pytest.fixture
def runtime_home(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    use_account_runtime_root(monkeypatch, tmp_path / "account")
    monkeypatch.setattr(environment_file, "environment_root", lambda: tmp_path / "data")
    monkeypatch.setattr(service_module, "_redirect_output_to_log", lambda _path: None)
    monkeypatch.setenv("SHOP_PROBE", "inherited")
    monkeypatch.chdir(tmp_path)
    return runtime_paths.runtime_home("shop")


def _observe_import(monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    observed: dict[str, Any] = {}

    def resolve(app_name: str) -> Any:
        observed["probe"] = os.environ.get("SHOP_PROBE")
        raise RuntimeError("boom")

    monkeypatch.setattr(app_registry, "resolve_app", resolve)
    return observed


def _file(folder: Path, content: str = "SHOP_PROBE=from-file\n", mode: int = 0o600) -> Path:
    path = folder / "shop.env"
    path.write_text(content, encoding="utf-8")
    path.chmod(mode)
    return path


def _start() -> int:
    return service_main(["--app", "shop", "--startup-attempt", _ATTEMPT])


def _startup_error(home: Path) -> dict[str, Any]:
    return json.loads(runtime_paths.startup_error_file(home).read_text(encoding="utf-8"))


def test_a_stored_file_applies_to_a_normal_runtime(
    monkeypatch: pytest.MonkeyPatch, runtime_home: Path, tmp_path: Path
) -> None:
    monkeypatch.delenv("SHOP_PROBE")
    environment_file.store_environment_file(runtime_home, _file(tmp_path))
    observed = _observe_import(monkeypatch)

    assert _start() == 1

    assert observed["probe"] == "from-file"
    os.environ.pop("SHOP_PROBE", None)


def test_the_file_wins_over_the_variables_of_the_caller(
    monkeypatch: pytest.MonkeyPatch, runtime_home: Path, tmp_path: Path
) -> None:
    environment_file.store_environment_file(runtime_home, _file(tmp_path))
    observed = _observe_import(monkeypatch)

    assert _start() == 1

    assert observed["probe"] == "from-file"


def test_a_supervised_runtime_uses_only_its_own_option(
    monkeypatch: pytest.MonkeyPatch, runtime_home: Path, tmp_path: Path
) -> None:
    environment_file.store_environment_file(runtime_home, _file(tmp_path))
    observed = _observe_import(monkeypatch)

    assert service_main(["--app", "shop", "--supervised"]) == 1

    assert observed["probe"] == "inherited"


def test_two_profiles_have_their_own_file(runtime_home: Path, tmp_path: Path) -> None:
    other = runtime_paths.profile_runtime_home("shop", "dev-checkout")
    path = _file(tmp_path)
    environment_file.store_environment_file(runtime_home, path)

    assert environment_file.stored_environment_file(runtime_home) == path
    assert environment_file.stored_environment_file(other) is None
    assert environment_file.forget_environment_file(runtime_home)
    assert not environment_file.forget_environment_file(runtime_home)
    assert environment_file.stored_environment("shop", runtime_home) == {}


def test_the_stored_record_is_private_and_holds_only_the_path(
    runtime_home: Path, tmp_path: Path
) -> None:
    path = _file(tmp_path)
    environment_file.store_environment_file(runtime_home, path)

    (record,) = (tmp_path / "data").glob("*.json")
    assert stat.S_IMODE(record.stat().st_mode) == 0o600
    assert json.loads(record.read_text(encoding="utf-8")) == {"environment_file": str(path)}


def test_a_file_that_others_can_read_is_refused_with_the_fix(
    runtime_home: Path, tmp_path: Path
) -> None:
    path = _file(tmp_path, mode=0o644)

    with pytest.raises(SupervisorError) as refused:
        environment_file.store_environment_file(runtime_home, path)

    assert str(refused.value) == f"{path} can be read by other users. Run: chmod 600 {path}"
    assert environment_file.stored_environment_file(runtime_home) is None


def test_a_missing_file_stops_the_start_with_the_path_and_the_fix(
    monkeypatch: pytest.MonkeyPatch, runtime_home: Path, tmp_path: Path
) -> None:
    path = _file(tmp_path)
    environment_file.store_environment_file(runtime_home, path)
    path.unlink()
    observed = _observe_import(monkeypatch)

    assert _start() == 1

    error = _startup_error(runtime_home)
    assert error["code"] == "application_runtime_environment_file_invalid"
    assert str(path) in error["message"]
    assert "stackemic mcp setup shop --no-environment-file" in error["message"]
    assert observed == {}


@pytest.mark.parametrize(
    ("profile", "command"),
    [
        ("dev-shop", "stackemic mcp setup --no-environment-file"),
        (None, "stackemic mcp setup shop --no-environment-file"),
    ],
)
def test_the_startup_error_names_the_command_for_the_app(
    monkeypatch: pytest.MonkeyPatch,
    runtime_home: Path,
    tmp_path: Path,
    profile: str | None,
    command: str,
) -> None:
    path = _file(tmp_path)
    environment_file.store_environment_file(runtime_home, path)
    path.unlink()
    monkeypatch.setattr(runtime_paths, "development_runtime_profile", lambda app: profile)

    with pytest.raises(SupervisorError) as refused:
        environment_file.stored_environment("shop", runtime_home)

    assert command in str(refused.value)


def test_values_are_in_no_error_and_no_log(
    monkeypatch: pytest.MonkeyPatch,
    runtime_home: Path,
    tmp_path: Path,
    capfd: pytest.CaptureFixture[str],
    caplog: pytest.LogCaptureFixture,
) -> None:
    path = _file(tmp_path)
    environment_file.store_environment_file(runtime_home, path)
    path.write_text("SHOP_KEY=FAKE-SECRET\nnot a line FAKE-SECRET\n", encoding="utf-8")
    _observe_import(monkeypatch)

    assert _start() == 1

    captured = capfd.readouterr()
    everything = f"{captured.out}{captured.err}{caplog.text}{_startup_error(runtime_home)}"
    assert "Line 2" in everything
    assert "FAKE-SECRET" not in everything
