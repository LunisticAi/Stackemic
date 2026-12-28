"""One installed application runs one runtime per profile.

A source checkout, where the app is installed in editable mode, gets its own
development profile, so each checkout runs beside the installed app and beside
the other checkouts.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from types import SimpleNamespace
from typing import Iterator

import pytest
from stackemic import runtime_profile
from stackemic.runtime.application_service import app_registry, paths, supervision
from stackemic.runtime.application_service.errors import ApplicationRuntimeError
from stackemic.tooling.cli import main
from stackemic.tooling.parser import build_parser

KEY = paths.RUNTIME_PROFILE_ENVIRONMENT_KEY


@pytest.fixture(autouse=True)
def _fresh_development_profiles() -> Iterator[None]:
    paths.development_runtime_profile.cache_clear()
    yield
    paths.development_runtime_profile.cache_clear()


class _Distribution:
    def __init__(self, direct_url: dict[str, object] | None) -> None:
        self.direct_url = direct_url

    def read_text(self, name: str) -> str | None:
        if name != "direct_url.json" or self.direct_url is None:
            return None
        return json.dumps(self.direct_url)


def _editable(source_root: Path) -> _Distribution:
    return _Distribution({"url": source_root.as_uri(), "dir_info": {"editable": True}})


def _installed_as(monkeypatch: pytest.MonkeyPatch, distributions: dict[str, _Distribution]) -> None:
    def find(name: str) -> SimpleNamespace:
        if name not in distributions:
            raise app_registry.InstalledAppNotFound(name)
        return SimpleNamespace(dist=distributions[name])

    monkeypatch.setattr(app_registry, "find_app_entry_point", find)


def _checkout(tmp_path: Path, name: str) -> Path:
    root = tmp_path / name
    (root / "packages" / "shop").mkdir(parents=True)
    (root / ".git").write_text("gitdir: elsewhere\n")
    return root / "packages" / "shop"


def _private(tmp_path: Path) -> Path:
    root = tmp_path / "runtimes"
    root.mkdir(mode=0o700)
    os.chmod(root, 0o700)
    return root


def test_no_profile_keeps_the_application_home(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv(KEY, raising=False)

    assert runtime_profile("app") is None
    assert paths.runtime_home("app").name.startswith("app-")


def test_each_profile_has_its_own_home(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv(KEY, raising=False)
    plain = paths.runtime_home("app")
    monkeypatch.setenv(KEY, "alice")
    alice = paths.runtime_home("app")
    monkeypatch.setenv(KEY, "bob")
    bob = paths.runtime_home("app")

    assert len({plain, alice, bob}) == 3
    assert alice.parent == plain.parent
    assert "alice" in alice.name
    assert runtime_profile("app") == "bob"


def test_application_name_and_profile_cannot_collide(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(KEY, "b")
    profiled = paths.runtime_home("a")
    monkeypatch.delenv(KEY)

    assert profiled.name != paths.runtime_home("a.b").name


@pytest.mark.parametrize("value", ["", " alice", "../up", "a/b", "a" * 65, ".hidden", "a\nb"])
def test_invalid_profile_is_refused(monkeypatch: pytest.MonkeyPatch, value: str) -> None:
    monkeypatch.setenv(KEY, value)

    with pytest.raises(ApplicationRuntimeError, match=KEY):
        paths.runtime_home("app")


def test_explicit_profile_home_ignores_the_profile_of_this_process(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv(KEY, "alice")
    alice = paths.runtime_home("app")
    monkeypatch.setenv(KEY, "bob")

    assert paths.profile_runtime_home("app", "alice") == alice
    assert paths.profile_runtime_home("app", None) != alice
    monkeypatch.delenv(KEY)
    assert paths.profile_runtime_home("app", None) == paths.runtime_home("app")


@pytest.mark.parametrize("value", ["", " alice", "../up", "a/b", "a" * 65, ".hidden", "a\nb"])
def test_invalid_explicit_profile_names_its_source(value: str) -> None:
    with pytest.raises(ApplicationRuntimeError, match="--profile"):
        paths.validate_runtime_profile(value, source="--profile")
    with pytest.raises(ApplicationRuntimeError, match="runtime profile"):
        paths.profile_runtime_home("app", value)


def test_valid_explicit_profile_is_returned() -> None:
    assert paths.validate_runtime_profile("live.v2_a-b", source="--profile") == "live.v2_a-b"


def test_source_checkout_gets_a_development_profile(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv(KEY, raising=False)
    _installed_as(monkeypatch, {"shop": _editable(_checkout(tmp_path, "feature tree"))})

    profile = runtime_profile("shop")

    assert profile is not None
    assert profile.startswith("dev-feature-tree-")
    assert paths.validate_runtime_profile(profile, source="test") == profile
    assert paths.runtime_home("shop") == paths.profile_runtime_home("shop", profile)
    assert paths.runtime_home("shop") != paths.profile_runtime_home("shop", None)


def test_each_checkout_has_its_own_runtime(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv(KEY, raising=False)
    homes = set()
    for name in ("main", "tree-a", "tree-b"):
        paths.development_runtime_profile.cache_clear()
        _installed_as(monkeypatch, {"shop": _editable(_checkout(tmp_path / name, "shop"))})
        homes.add(paths.runtime_home("shop"))

    assert len(homes) == 3


def test_checkout_profile_follows_the_real_folder(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv(KEY, raising=False)
    source = _checkout(tmp_path, "real")
    link = tmp_path / "link"
    link.symlink_to(tmp_path / "real")
    _installed_as(monkeypatch, {"shop": _editable(source)})
    real = runtime_profile("shop")
    paths.development_runtime_profile.cache_clear()
    _installed_as(monkeypatch, {"shop": _editable(link / "packages" / "shop")})

    assert runtime_profile("shop") == real


def test_checkout_profile_without_a_repository_uses_the_source_folder(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv(KEY, raising=False)
    source = tmp_path / ("x" * 80) / "my shop!"
    source.mkdir(parents=True)
    _installed_as(monkeypatch, {"shop": _editable(source)})

    profile = runtime_profile("shop")

    assert profile is not None
    assert profile.startswith("dev-my-shop-")
    assert len(profile) <= 64


def test_checkout_profile_survives_a_removed_checkout(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv(KEY, raising=False)
    _installed_as(monkeypatch, {"shop": _editable(tmp_path / "gone" / "shop")})

    profile = runtime_profile("shop")

    assert profile is not None
    assert profile.startswith("dev-shop-")


def test_explicit_profile_wins_over_the_checkout_profile(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _installed_as(monkeypatch, {"shop": _editable(_checkout(tmp_path, "tree"))})
    monkeypatch.setenv(KEY, "alice")

    assert runtime_profile("shop") == "alice"
    assert paths.runtime_home("shop") == paths.profile_runtime_home("shop", "alice")


@pytest.mark.parametrize(
    "direct_url",
    [
        None,
        {"url": "file:///tmp/shop-1.0-py3-none-any.whl", "archive_info": {}},
        {"url": "file:///srv/shop", "dir_info": {}},
        {"url": "https://example.invalid/shop", "dir_info": {"editable": True}},
    ],
    ids=["registry", "wheel", "directory", "remote"],
)
def test_installed_app_keeps_the_default_runtime(
    monkeypatch: pytest.MonkeyPatch, direct_url: dict[str, object] | None
) -> None:
    monkeypatch.delenv(KEY, raising=False)
    _installed_as(monkeypatch, {"shop": _Distribution(direct_url)})

    assert runtime_profile("shop") is None
    assert paths.runtime_home("shop") == paths.profile_runtime_home("shop", None)


def test_checkout_profile_is_read_once_per_process(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv(KEY, raising=False)
    calls: list[str] = []
    source = _checkout(tmp_path, "tree")

    def find(name: str) -> SimpleNamespace:
        calls.append(name)
        return SimpleNamespace(dist=_editable(source))

    monkeypatch.setattr(app_registry, "find_app_entry_point", find)
    for _ in range(3):
        paths.runtime_home("shop")

    assert calls == ["shop"]


def test_supervisor_runs_the_checkout_profile(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv(paths.ISOLATED_RUNTIME_ROOT_ENVIRONMENT_KEY, raising=False)
    monkeypatch.delenv(KEY, raising=False)
    _installed_as(monkeypatch, {"app": _editable(_checkout(tmp_path, "tree"))})

    argv = supervision.supervised_service_argv(_registration(tmp_path))

    assert argv[argv.index("--profile") + 1] == runtime_profile("app")


def test_runtime_command_reports_the_checkout_profile(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv(KEY, raising=False)
    monkeypatch.setenv(paths.ISOLATED_RUNTIME_ROOT_ENVIRONMENT_KEY, str(_private(tmp_path)))
    _installed_as(monkeypatch, {"shop": _editable(_checkout(tmp_path, "tree"))})

    assert main(["runtime", "status", "shop"]) == 0

    assert json.loads(capsys.readouterr().out)["profile"] == runtime_profile("shop")


def _registration(tmp_path: Path) -> supervision.SupervisorRegistration:
    manager = supervision.SupervisorManager.SYSTEMD
    return supervision.SupervisorRegistration(
        app_name="app",
        manager=manager,
        label=supervision.supervisor_label("app", manager),
        unit_path=supervision.supervisor_unit_path("app", manager),
        interpreter=tmp_path / "python",
        environment_prefix=tmp_path,
        environment_file=None,
        starts_at=supervision.SupervisorStart.LOGIN,
    )


def test_supervisor_runs_the_profile_it_was_registered_for(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv(paths.ISOLATED_RUNTIME_ROOT_ENVIRONMENT_KEY, raising=False)
    monkeypatch.delenv(KEY, raising=False)
    plain = _registration(tmp_path)
    monkeypatch.setenv(KEY, "alice")
    alice = _registration(tmp_path)

    assert plain.label != alice.label
    assert plain.unit_path != alice.unit_path
    default_argv = _argv_without_profile(plain, monkeypatch)
    assert default_argv[default_argv.index("--profile") + 1] == paths.DEFAULT_RUNTIME_PROFILE
    monkeypatch.setenv(KEY, "alice")
    argv = supervision.supervised_service_argv(alice)
    assert argv[argv.index("--profile") + 1] == "alice"


def _argv_without_profile(
    registration: supervision.SupervisorRegistration, monkeypatch: pytest.MonkeyPatch
) -> list[str]:
    monkeypatch.delenv(KEY)
    return supervision.supervised_service_argv(registration)


@pytest.mark.parametrize(
    "arguments",
    [
        ("start", "app"),
        ("status", "app"),
        ("stop", "app"),
        ("stack", "app"),
        ("service", "install", "app"),
        ("service", "uninstall", "app"),
        ("service", "status", "app"),
    ],
    ids=" ".join,
)
def test_every_runtime_command_takes_a_profile(arguments: tuple[str, ...]) -> None:
    parsed = build_parser().parse_args(["runtime", *arguments, "--profile", "alice"])

    assert parsed.profile == "alice"


def test_runtime_command_reports_the_selected_profile(
    capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(KEY, "placeholder")

    assert main(["runtime", "status", "absent-application", "--profile", "alice"]) == 0

    assert json.loads(capsys.readouterr().out)["profile"] == "alice"


def test_runtime_command_refuses_an_invalid_profile(
    capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(KEY, "placeholder")

    assert main(["runtime", "status", "app", "--profile", "../up"]) == 2

    assert KEY in capsys.readouterr().out


def test_default_selects_the_default_runtime_over_the_checkout_profile(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _installed_as(monkeypatch, {"shop": _editable(_checkout(tmp_path, "tree"))})
    monkeypatch.setenv(KEY, "default")

    assert paths.DEFAULT_RUNTIME_PROFILE == "default"
    assert runtime_profile("shop") is None
    assert paths.runtime_home("shop") == paths.profile_runtime_home("shop", None)


def test_default_is_not_a_profile_name() -> None:
    with pytest.raises(ApplicationRuntimeError, match="default runtime"):
        paths.validate_runtime_profile("default", source="--profile")
    with pytest.raises(ApplicationRuntimeError, match="default runtime"):
        paths.profile_runtime_home("app", "default")


def test_selected_profile_maps_default_to_the_default_runtime() -> None:
    assert paths.selected_runtime_profile("default", source="--profile") is None
    assert paths.selected_runtime_profile("alice", source="--profile") == "alice"
    with pytest.raises(ApplicationRuntimeError, match="--profile"):
        paths.selected_runtime_profile("../up", source="--profile")


def test_runtime_command_selects_the_default_profile_over_the_checkout_profile(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(KEY, "placeholder")
    monkeypatch.setenv(paths.ISOLATED_RUNTIME_ROOT_ENVIRONMENT_KEY, str(_private(tmp_path)))
    _installed_as(monkeypatch, {"shop": _editable(_checkout(tmp_path, "tree"))})

    assert main(["runtime", "stop", "shop", "--profile", "default"]) == 0

    receipt = json.loads(capsys.readouterr().out)
    assert receipt["outcome"] == "absent"
    assert receipt["profile"] is None
    assert receipt["runtime_home"] == str(paths.profile_runtime_home("shop", None))


def test_supervisor_runs_the_default_profile_that_was_selected(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A supervised default runtime stays the default one in an editable environment."""
    monkeypatch.delenv(paths.ISOLATED_RUNTIME_ROOT_ENVIRONMENT_KEY, raising=False)
    _installed_as(monkeypatch, {"app": _editable(_checkout(tmp_path, "tree"))})
    monkeypatch.setenv(KEY, "default")

    argv = supervision.supervised_service_argv(_registration(tmp_path))

    assert argv[argv.index("--profile") + 1] == "default"


def test_other_profiles_name_each_live_runtime_of_the_app(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from contextlib import ExitStack

    from stackemic.databases.file_lock import exclusive_file_lock
    from stackemic.runtime.application_service.coordination import other_profile_runtimes

    monkeypatch.setenv(paths.ISOLATED_RUNTIME_ROOT_ENVIRONMENT_KEY, str(_private(tmp_path)))
    dev = "dev-tree-0123456789"
    default_home = paths.profile_runtime_home("shop", None)
    dev_home = paths.profile_runtime_home("shop", dev)
    idle_home = paths.profile_runtime_home("shop", "idle")
    # Its folder name starts with the folder name of "shop" and a dash.
    other_app_home = paths.profile_runtime_home("shop-api", None)
    for home in (default_home, dev_home, idle_home, other_app_home):
        home.mkdir(mode=0o700, parents=True)
    paths.service_lock_file(idle_home).write_bytes(b"77")

    with ExitStack() as held:
        for home, pid in ((default_home, b"4242"), (dev_home, b"4343"), (other_app_home, b"99")):
            held.enter_context(
                exclusive_file_lock(paths.service_lock_file(home), payload=pid, timeout=0)
            )

        assert other_profile_runtimes("shop", dev) == [
            {"database": None, "pid": 4242, "profile": None, "runtime_home": str(default_home)}
        ]
        assert other_profile_runtimes("shop", None) == [
            {"database": None, "pid": 4343, "profile": dev, "runtime_home": str(dev_home)}
        ]
        assert other_profile_runtimes("shop", "idle") == [
            {"database": None, "pid": 4242, "profile": None, "runtime_home": str(default_home)},
            {"database": None, "pid": 4343, "profile": dev, "runtime_home": str(dev_home)},
        ]


def _write_database_record(home: Path, info: dict[str, object]) -> None:
    import json

    record = paths.runtime_database_file(home)
    record.write_text(json.dumps(info), encoding="utf-8")
    record.chmod(0o600)


def test_other_profiles_name_the_database_of_each_live_runtime(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from stackemic.databases.file_lock import exclusive_file_lock
    from stackemic.runtime.application_service.coordination import (
        other_profile_runtimes,
        runtime_database,
    )

    monkeypatch.setenv(paths.ISOLATED_RUNTIME_ROOT_ENVIRONMENT_KEY, str(_private(tmp_path)))
    default_home = paths.profile_runtime_home("shop", None)
    dev_home = paths.profile_runtime_home("shop", "alice")
    for home in (default_home, dev_home):
        home.mkdir(mode=0o700, parents=True)
    _write_database_record(default_home, {"pid": 4242, "database": "/data/shop.db"})
    # A record that a crashed runtime left behind names no live database.
    _write_database_record(dev_home, {"pid": 4343, "database": "/data/stale.db"})

    with exclusive_file_lock(paths.service_lock_file(default_home), payload=b"4242", timeout=0):
        assert runtime_database(default_home) == "/data/shop.db"
        assert runtime_database(dev_home) is None
        assert other_profile_runtimes("shop", "alice") == [
            {
                "database": "/data/shop.db",
                "pid": 4242,
                "profile": None,
                "runtime_home": str(default_home),
            }
        ]
    assert runtime_database(default_home) is None


def test_other_profiles_are_empty_without_a_runtime_folder(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from stackemic.runtime.application_service.coordination import other_profile_runtimes

    monkeypatch.setenv(paths.ISOLATED_RUNTIME_ROOT_ENVIRONMENT_KEY, str(_private(tmp_path)))

    assert other_profile_runtimes("shop", None) == []


def _environment(tmp_path: Path, name: str, direct_url: dict[str, object] | None) -> Path:
    prefix = tmp_path / name
    site = (
        prefix / "Lib" / "site-packages"
        if os.name == "nt"
        else prefix / "lib" / "python3.14" / "site-packages"
    )
    metadata = site / "shop-1.0.dist-info"
    metadata.mkdir(parents=True)
    (metadata / "METADATA").write_text("Metadata-Version: 2.1\nName: shop\nVersion: 1.0\n")
    (metadata / "entry_points.txt").write_text("[stackemic.apps]\nshop = shop.app:api\n")
    if direct_url is not None:
        (metadata / "direct_url.json").write_text(json.dumps(direct_url))
    return prefix


def test_another_environment_gives_the_profile_that_its_own_process_selects(
    tmp_path: Path,
) -> None:
    source = _checkout(tmp_path, "users-api")
    editable = _environment(
        tmp_path, "editable", {"url": source.as_uri(), "dir_info": {"editable": True}}
    )
    wheel = _environment(tmp_path, "wheel", None)

    assert paths.environment_runtime_profile("shop", editable) == paths.checkout_runtime_profile(
        source
    )
    assert paths.environment_runtime_profile("shop", wheel) is None
    assert paths.environment_runtime_profile("other", editable) is None
    assert paths.environment_runtime_profile("shop", tmp_path / "absent") is None


def test_selected_profile_applies_to_one_app_until_the_block_ends(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv(KEY, raising=False)
    before = paths.runtime_home("shop")

    with paths.select_runtime_profile("shop", "dev-shop-1"):
        assert paths.runtime_home("shop") == paths.profile_runtime_home("shop", "dev-shop-1")
        assert runtime_profile("other") is None
        monkeypatch.setenv(KEY, "alice")
        assert runtime_profile("shop") == "alice"
        monkeypatch.delenv(KEY)

    assert paths.runtime_home("shop") == before
