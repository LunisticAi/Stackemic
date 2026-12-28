"""@watch declares a private method that the route watcher calls when a file changes."""

from __future__ import annotations

import pytest
from stackemic import BaseModel, Stack, job, network, watch
from stackemic.core.models.decorators import GET


def test_watch_with_one_path_records_the_default_watcher() -> None:
    class Feed(BaseModel):
        __tablename__ = "watch_one_path"
        id: int

        @watch("a.json")
        def reload(self) -> None:
            return None

    assert Feed.get_private_methods()["reload"]["metadata"] == {"watchers": {"default": "a.json"}}
    assert "reload" not in Feed.get_http_methods()


def test_watch_with_named_paths_keeps_the_names() -> None:
    class Feed(BaseModel):
        __tablename__ = "watch_named_paths"
        id: int

        @watch(feed="a.json", plans="b.json")
        def reload(self) -> None:
            return None

    assert Feed.get_private_methods()["reload"]["metadata"] == {
        "watchers": {"feed": "a.json", "plans": "b.json"}
    }


def test_watch_without_a_path_raises() -> None:
    with pytest.raises(TypeError, match="@watch needs a path"):
        watch()
    with pytest.raises(TypeError, match="@watch needs a path"):
        watch(lambda self: None)


def test_watch_with_a_path_and_named_paths_raises() -> None:
    with pytest.raises(ValueError, match="one path or named paths, not both"):
        watch("a.json", feed="b.json")


def test_watch_with_an_empty_path_raises() -> None:
    with pytest.raises(TypeError, match="must be a non-empty string"):
        watch("")
    with pytest.raises(TypeError, match="must be a non-empty string"):
        watch(feed="  ")


def test_a_watch_method_takes_no_parameter_besides_self() -> None:
    def reload(self, extra: int) -> None:
        return None

    with pytest.raises(TypeError, match="without parameters besides self"):
        watch("a.json")(reload)


def _run():
    async def run(self) -> None:
        return None

    return run


def test_watch_cannot_share_a_method_with_another_kind() -> None:
    with pytest.raises(TypeError, match="watcher= on the HTTP decorator"):
        watch("a.json")(GET(_run()))
    with pytest.raises(TypeError, match="watcher= on the HTTP decorator"):
        GET(watch("a.json")(_run()))
    with pytest.raises(TypeError, match="watch method and a job"):
        job(watch("a.json")(_run()))
    with pytest.raises(TypeError, match="also be a job"):
        watch("a.json")(job(_run()))
    with pytest.raises(TypeError, match="watch method and a network task"):
        network(watch("a.json")(_run()))
    with pytest.raises(TypeError, match="also be a network task"):
        watch("a.json")(network(_run()))


def test_watch_on_a_root_verb_name_raises() -> None:
    with pytest.raises(TypeError, match="reserved route name"):

        class Feed(Stack(BaseModel)):
            @watch("a.json")
            def get(self) -> None:
                return None


@pytest.mark.parametrize("descriptor", [staticmethod, classmethod])
def test_a_watch_method_under_a_static_or_class_descriptor_raises(descriptor: type) -> None:
    with pytest.raises(TypeError, match="unsupported descriptor style for private methods"):

        class Feed(BaseModel):
            __tablename__ = f"watch_{descriptor.__name__}"
            id: int

            @descriptor
            @watch("a.json")
            def reload(self) -> None:
                return None

    with pytest.raises(TypeError, match="unsupported descriptor style"):

        class StackFeed(Stack(BaseModel)):
            @descriptor
            @watch("a.json")
            def reload(self) -> None:
                return None


def test_a_stack_watch_method_is_a_private_method_with_its_watchers() -> None:
    class Feed(Stack(BaseModel)):
        @watch(feed="a.json")
        def reload(self) -> None:
            return None

    methods = Feed.get_private_methods()
    assert methods["reload"]["metadata"] == {"watchers": {"feed": "a.json"}}
    assert list(Feed.get_config().iter_routes()) == []


def test_watch_is_a_public_export() -> None:
    import stackemic

    assert stackemic.watch is watch
    assert "watch" in stackemic.__all__
