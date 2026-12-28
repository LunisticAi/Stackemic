from __future__ import annotations

import pytest
from stackemic.core.models.decorators import GET, watch
from stackemic.core.models.watch_targets import Folder, compile_glob, folder_selects
from stackemic.files.errors import FilePathError


def test_defaults_are_valid() -> None:
    folder = Folder()
    assert folder.path == ""
    assert folder.include == ("**",)
    assert folder.tenant == "current"


def test_paths_are_validated() -> None:
    with pytest.raises(FilePathError):
        Folder("../x")
    with pytest.raises(FilePathError):
        Folder("/abs")
    with pytest.raises(FilePathError):
        Folder(tenant="a/b")


def test_bad_glob_is_a_value_error() -> None:
    with pytest.raises(ValueError):
        Folder("a", include=("[ab",))
    with pytest.raises(ValueError):
        Folder("a", exclude=("/x",))
    with pytest.raises(ValueError):
        Folder("a", include=("a//b",))


def test_glob_matching() -> None:
    json = compile_glob("**/*.json")
    assert json.match("a.json") and json.match("x/y/a.json")
    assert not json.match("a.md")
    legacy = compile_glob("legacy/**")
    assert legacy.match("legacy/a") and legacy.match("legacy/x/y")
    assert not legacy.match("legacyx/a")
    assert not compile_glob("*.md").match("x/a.md")
    assert compile_glob("a?.[xy]").match("ab.x")
    assert not compile_glob("a?.[!xy]").match("ab.x")


def test_include_string_becomes_a_tuple() -> None:
    assert Folder("a", include="*.json").include == ("*.json",)


def test_ranges_and_enums_are_validated() -> None:
    for bad in (
        {"poll_interval": 0},
        {"settle_seconds": -1},
        {"settle_seconds": 2.0, "max_settle_seconds": 1.0},
        {"max_entries": 0},
        {"missing": "x"},
        {"scope": "x"},
        {"overlap": "x"},
    ):
        with pytest.raises(ValueError):
            Folder("a", **bad)


def test_folder_is_hashable_and_equal_by_value() -> None:
    assert Folder("a") == Folder("a")
    assert len({Folder("a"), Folder("a"), Folder("b")}) == 2


def test_folder_selects_applies_include_then_exclude() -> None:
    folder = Folder("a", include=("**/*.json",), exclude=("tmp/**",))
    assert folder_selects(folder, "x/a.json")
    assert not folder_selects(folder, "tmp/a.json")
    assert not folder_selects(folder, "x/a.md")


def test_watch_decorator_accepts_a_folder_and_mixed_targets() -> None:
    @watch(Folder("projects"))
    def one(self) -> None: ...

    @watch(projects=Folder("projects"), cfg="cfg.json")
    def two(self) -> None: ...

    assert one._stackemic_watch_metadata["watchers"] == {"default": Folder("projects")}
    assert two._stackemic_watch_metadata["watchers"] == {
        "projects": Folder("projects"),
        "cfg": "cfg.json",
    }


def test_watch_decorator_rejects_other_types() -> None:
    with pytest.raises(TypeError):
        watch(123)  # type: ignore[arg-type]


def test_http_decorator_validates_watcher_targets() -> None:
    GET("/x", watcher=Folder("a"))(lambda self: None)
    GET("/x", watchers={"a": Folder("a"), "b": "b.json"})(lambda self: None)
    with pytest.raises(TypeError):
        GET("/y", watcher=5)(lambda self: None)  # type: ignore[arg-type]


def test_recursive_is_a_boolean_in_the_config_data() -> None:
    assert Folder("a").to_dict()["recursive"] is True
    assert Folder("a", recursive=False).to_dict()["recursive"] is False
    assert Folder("a") != Folder("a", recursive=False)
    with pytest.raises(TypeError, match="recursive"):
        Folder("a", recursive="no")  # type: ignore[arg-type]
