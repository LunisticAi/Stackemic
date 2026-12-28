import pytest
from stackemic import GET


def test_watcher_decorator_normalizes_default_watcher() -> None:
    @GET(watcher="./config.json")
    def current(self):
        return {}

    assert current._http_metadata["watchers"] == {"default": "./config.json"}


def test_watcher_decorator_preserves_named_watchers() -> None:
    @GET(watchers={"config": "./config.json", "tabs": "./tabs.json"})
    def current(self):
        return {}

    assert current._http_metadata["watchers"] == {
        "config": "./config.json",
        "tabs": "./tabs.json",
    }


def test_watcher_decorator_rejects_default_and_named_watchers_together() -> None:
    with pytest.raises(ValueError, match="Cannot supply both watcher and watchers"):

        @GET(watcher="./config.json", watchers={"tabs": "./tabs.json"})
        def current(self):
            return {}
