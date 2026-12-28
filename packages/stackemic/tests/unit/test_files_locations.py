from __future__ import annotations

import tempfile
from pathlib import Path

import pytest
from stackemic.files import (
    APP_LOCATIONS,
    FILES_ROOT_ENV,
    LOCATIONS,
    SHAREABLE_LOCATIONS,
    Files,
    FilesConfigError,
)
from stackemic.files import locations as locations_module
from stackemic.files.locations import resolve_locations


@pytest.fixture(autouse=True)
def _clean_env(monkeypatch):
    monkeypatch.delenv(FILES_ROOT_ENV, raising=False)


def _resolve(config=None, *, mode="prod", project_root=None):
    return resolve_locations(
        config or Files(),
        project_key="demo",
        mode=mode,
        project_root=project_root or Path("/proj"),
    )


def test_explicit_location_wins_over_root_env_and_dev(tmp_path, monkeypatch):
    monkeypatch.setenv(FILES_ROOT_ENV, str(tmp_path / "env"))
    config = Files(root=tmp_path / "root", locations={"data": tmp_path / "explicit"})
    result = _resolve(config, mode="dev")
    assert result["data"] == tmp_path / "explicit"
    assert result["config"] == tmp_path / "root" / "config"


def test_root_wins_over_env_and_dev(tmp_path, monkeypatch):
    monkeypatch.setenv(FILES_ROOT_ENV, str(tmp_path / "env"))
    result = _resolve(Files(root=tmp_path / "root"), mode="dev")
    for name in APP_LOCATIONS:
        assert result[name] == tmp_path / "root" / name


def test_env_wins_over_dev(tmp_path, monkeypatch):
    monkeypatch.setenv(FILES_ROOT_ENV, str(tmp_path / "env"))
    result = _resolve(mode="dev")
    assert result["logs"] == tmp_path / "env" / "logs"


def test_empty_env_is_ignored(monkeypatch):
    monkeypatch.setenv(FILES_ROOT_ENV, "")
    result = _resolve(mode="dev", project_root=Path("/proj"))
    assert result["data"] == Path("/proj/.stackemic/files/data")


def test_dev_mode_uses_project_folder():
    result = _resolve(mode="dev", project_root=Path("/proj"))
    for name in APP_LOCATIONS:
        assert result[name] == Path("/proj/.stackemic/files") / name


def test_relative_env_value_is_refused(monkeypatch):
    monkeypatch.setenv(FILES_ROOT_ENV, "relative/dir")
    with pytest.raises(FilesConfigError):
        _resolve()


class _FakePlatformDirs:
    def __init__(self, appname=None, appauthor=None, roaming=False, **_):
        self.appname = appname
        self.appauthor = appauthor
        self.roaming = roaming
        base = Path("/same")
        # Mimic macOS and Windows: one folder for data, config, and state.
        self.user_data_path = base / ("roam" if roaming else "app")
        self.user_config_path = self.user_data_path
        self.user_state_path = self.user_data_path
        self.user_cache_path = Path("/cache") / appname
        self.user_log_path = Path("/log") / appname
        self.user_runtime_path = Path("/run") / appname
        self.site_data_path = Path("/site/data") / appname
        self.site_config_path = Path("/site/config") / appname
        self.site_cache_path = Path("/site/cache") / appname


def test_platformdirs_locations_get_one_folder_each(monkeypatch):
    monkeypatch.setattr(locations_module, "PlatformDirs", _FakePlatformDirs)
    result = _resolve()
    assert result["data"] == Path("/same/app/data")
    assert result["config"] == Path("/same/app/config")
    assert result["state"] == Path("/same/app/state")
    assert result["roaming"] == Path("/same/roam/roaming")
    assert result["cache"] == Path("/cache/demo/cache")
    assert result["logs"] == Path("/log/demo/logs")
    assert result["runtime"] == Path("/run/demo/runtime")
    assert result["temp"] == Path(tempfile.gettempdir()) / "demo" / "temp"
    assert len({result["data"], result["config"], result["state"]}) == 3


def test_site_and_user_locations(monkeypatch):
    monkeypatch.setattr(locations_module, "PlatformDirs", _FakePlatformDirs)
    for attr, value in {
        "user_documents_path": "/u/documents",
        "user_downloads_path": "/u/downloads",
        "user_desktop_path": "/u/desktop",
        "user_pictures_path": "/u/pictures",
        "user_videos_path": "/u/videos",
        "user_music_path": "/u/music",
    }.items():
        monkeypatch.setattr(locations_module, attr, lambda value=value: Path(value))
    result = _resolve()
    assert result["site_data"] == Path("/site/data/demo")
    assert result["site_config"] == Path("/site/config/demo")
    assert result["site_cache"] == Path("/site/cache/demo")
    assert result["documents"] == Path("/u/documents")
    assert result["music"] == Path("/u/music")


def test_project_is_project_root_and_all_names_present(tmp_path):
    result = _resolve(project_root=tmp_path, mode="dev")
    assert result["project"] == tmp_path
    assert set(result) == set(LOCATIONS)
    with pytest.raises(TypeError):
        result["data"] = tmp_path  # type: ignore[index]


def test_resolve_creates_no_folder(tmp_path):
    _resolve(Files(root=tmp_path / "root"))
    assert not (tmp_path / "root").exists()


def test_unknown_location_key_is_refused(tmp_path):
    with pytest.raises(FilesConfigError):
        Files(locations={"documents": tmp_path})


def test_relative_paths_are_refused():
    with pytest.raises(FilesConfigError):
        Files(root="relative")
    with pytest.raises(FilesConfigError):
        Files(locations={"data": "relative"})


def test_network_keys_must_name_a_shareable_location_and_a_clean_folder():
    assert SHAREABLE_LOCATIONS == ("data", "roaming", "config")
    for key in ("cache", "data/", "data//a", "data/../a", "data/./a", "data/a/", "/data"):
        with pytest.raises(FilesConfigError):
            Files(network={key: "local"})


def test_network_values_are_local_or_multi_writer():
    for value in ("owner", "shared", 3):
        with pytest.raises(FilesConfigError):
            Files(network={"data": value})
    files = Files(network={"config": "multi_writer", "data/cache": "local"})
    assert dict(files.network) == {"config": "multi_writer", "data/cache": "local"}
    with pytest.raises(TypeError):
        files.network["data"] = "local"  # type: ignore[index]
