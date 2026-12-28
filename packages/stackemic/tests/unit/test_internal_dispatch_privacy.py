from pathlib import Path
from types import SimpleNamespace

from stackemic import Stackemic
from stackemic.core.contracts.config import ConfigGraph, RouteSpec
from stackemic.runtime.serve.execution import managed


def test_application_surface_does_not_expose_private_dispatch() -> None:
    assert "internal" not in Stackemic.__dict__
    assert "ainternal" not in Stackemic.__dict__
    assert "internal" not in managed.ManagedExecutionService.__dict__
    assert not hasattr(managed, "InternalFacade")
    assert "InternalFacade" not in managed.__all__


def test_active_docs_do_not_teach_private_dispatch_facades() -> None:
    root = Path(__file__).resolve().parents[4]
    paths = (
        root / "README.md",
        root / "docs/developer/01-architecture/04-request-pipeline.md",
        root / "docs/user/06-capabilities/12-python-client.md",
        root / "docs/user/02-tutorial/01-first-app.md",
        root / "docs/user/10-reference/16-plugin-contracts.md",
    )
    for path in paths:
        content = path.read_text(encoding="utf-8")
        assert "api.internal(" not in content, path
        assert "api.ainternal(" not in content, path


def test_installed_indexes_replace_route_lookup() -> None:
    def first(self) -> None:
        return None

    def second(self) -> None:
        return None

    def route(path: str, handler) -> RouteSpec:
        return RouteSpec(
            id="",
            owner="Owner",
            path=path,
            http_method="GET",
            method_name=handler.__name__,
            handler=handler,
        )

    first_route = route("/first", first)
    second_route = route("/second", second)
    config = ConfigGraph()
    config.add_route(first_route)
    app = SimpleNamespace(_stacks=[], config=config, _stack_application_names={})
    service = managed.ManagedExecutionService(app, executor=None)
    assert service.route_for_callable(first) is first_route
    assert service.route_for_callable(second) is None

    replacement = ConfigGraph()
    replacement.add_route(second_route)
    service.install_indexes(service.prepare_indexes(stacks=(), config=replacement))

    assert service.route_for_callable(second) is second_route
    assert service.route_for_callable(first) is None
