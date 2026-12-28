import stackemic.plugins.push as push


def test_the_package_imports() -> None:
    assert push.__all__


def test_every_exported_name_exists() -> None:
    for name in push.__all__:
        assert getattr(push, name) is not None, name
