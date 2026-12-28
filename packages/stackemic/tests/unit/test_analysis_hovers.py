from pathlib import Path

from stackemic.tooling.analysis.hovers import endpoint_hover
from stackemic.tooling.analysis.metadata_types import (
    MetadataArtifacts,
    MetadataField,
    MetadataModel,
    MetadataRoute,
    MetadataSnapshot,
    MetadataSource,
)
from stackemic.tooling.analysis.reconciler import reconcile_source_metadata
from stackemic.tooling.analysis.source_index import index_source


def _metadata_snapshot() -> MetadataSnapshot:
    return MetadataSnapshot(
        config={},
        models={
            "__main__:User": MetadataModel(
                name="User",
                module="__main__",
                tablename="users",
                route_base="users",
                fields=(MetadataField(name="user_id", type="int"),),
            )
        },
        routes=(
            MetadataRoute(
                id="User:POST:/create",
                owner="User",
                path="/create",
                http_method="POST",
                method_name="create",
                authored_route="create",
                owner_id="__main__:User",
            ),
            MetadataRoute(
                id="User:GET:/users",
                owner="User",
                path="/users",
                http_method="GET",
                method_name="list",
                authored_route="users",
                owner_id="__main__:User",
            ),
        ),
        stacks={},
        source=MetadataSource(),
        artifacts=MetadataArtifacts(),
    )


def _reconciled(doc_text: str):
    source = index_source(Path("/tmp/hover.py"), doc_text)
    return reconcile_source_metadata(
        source,
        _metadata_snapshot(),
        source_module="__main__",
    )


def test_endpoint_hover_renders_http_method() -> None:
    source = """\
from stackemic import Model, POST

class User(Model):
    @POST("/create")
    def create(self):
        pass
"""
    reconciled = _reconciled(source)
    user = next(model for model in reconciled.models if model.metadata_name == "User")
    method = next(method for method in user.source.methods if method.name == "create")
    endpoint = next(ep for ep in reconciled.endpoints if ep.source == method)
    hover = endpoint_hover(method, user.source, endpoint, reconciled)
    value = hover["contents"]["value"]
    assert value.startswith("### `POST /create`")
    assert "Route id" not in value


def test_endpoint_hover_falls_back_to_method_name_route() -> None:
    source = """\
from stackemic import Model, GET

class User(Model):
    @GET("/users")
    def list(self):
        pass
"""
    reconciled = _reconciled(source)
    user = next(model for model in reconciled.models if model.metadata_name == "User")
    method = next(method for method in user.source.methods if method.name == "list")
    endpoint = next(ep for ep in reconciled.endpoints if ep.source == method)
    hover = endpoint_hover(method, user.source, endpoint, reconciled)
    value = hover["contents"]["value"]
    assert value.startswith("### `GET /users`")


def test_method_contract_hover_renders_authored_endpoint_contract() -> None:
    source = """\
from stackemic import BaseModel, Stack, GET, POST, Session

class User(Stack(BaseModel)):
    __tablename__ = "users"
    user_id: int

    @GET("/users")
    def get(self, user_id: int, status: str):
        return Session.query(User).all()

    @POST("/create")
    def create(self, status):
        return Session.query(User).all()
"""
    facts = reconcile_source_metadata(
        index_source(Path("/tmp/hover.py"), source), _metadata_snapshot(), source_module="__main__"
    )
    user = next(model for model in facts.models if model.metadata_name == "User")
    get_method = next(method for method in user.source.methods if method.name == "get")
    get_endpoint = next(ep for ep in facts.endpoints if ep.source == get_method)
    get_hover = endpoint_hover(get_method, user.source, get_endpoint, facts)
    get_value = get_hover["contents"]["value"]
    assert "- `user_id` (query, `int`, required)" in get_value
    assert "- `status` (query, `str`, required)" in get_value

    method = next(method for method in user.source.methods if method.name == "create")
    endpoint = next(ep for ep in facts.endpoints if ep.source == method)
    hover = endpoint_hover(method, user.source, endpoint, facts)
    value = hover["contents"]["value"]
    assert value.startswith("### `POST /create`")
    assert "Supported modes" not in value
    assert "Blocked modes" not in value
    assert "Method state" not in value
    assert "Override status" not in value


def _kind_hover_value(source: str, method_name: str) -> str:
    reconciled = _reconciled(source)
    user = next(model for model in reconciled.models if model.metadata_name == "User")
    method = next(method for method in user.source.methods if method.name == method_name)
    hover = endpoint_hover(method, user.source, None, reconciled)
    return hover["contents"]["value"]


def test_private_method_hover_has_no_route() -> None:
    source = """\
from stackemic import Model

class User(Model):
    def helper(self, value):
        return value
"""
    value = _kind_hover_value(source, "helper")
    assert value.startswith("### Stackemic private method `helper`")
    assert "- Parameters: `self, value`" in value
    assert "Path:" not in value
    assert "HTTP method:" not in value


def test_watch_method_hover_lists_the_watched_files() -> None:
    source = """\
from stackemic import Model, watch

class User(Model):
    @watch("data/users.json", templates="templates")
    def reload(self):
        pass
"""
    value = _kind_hover_value(source, "reload")
    assert value.startswith("### Stackemic @watch method `reload`")
    assert "- Watched files: `default='data/users.json', templates='templates'`" in value
    assert "Path:" not in value
    assert "HTTP method:" not in value


def test_watch_method_hover_lists_the_watched_folders() -> None:
    source = """\
from stackemic import Model, watch, Folder

class User(Model):
    @watch(projects=Folder("projects", include=("**/*.json",)), cfg="cfg.json")
    def reload(self):
        pass
"""
    value = _kind_hover_value(source, "reload")
    assert '- Watched files: `projects=projects/ (include: **/*.json), cfg="cfg.json"`' in value


def test_job_method_hover_shows_the_queue() -> None:
    source = """\
from stackemic import Model, job

class User(Model):
    @job(queue="imports")
    async def sync(self):
        pass
"""
    value = _kind_hover_value(source, "sync")
    assert value.startswith("### Stackemic @job method `sync`")
    assert "- Queue: `'imports'`" in value
    assert "- Schedule: `none`" in value
    assert "Path:" not in value
    assert "HTTP method:" not in value


def test_job_method_hover_without_a_queue_shows_local() -> None:
    source = """\
from stackemic import Model, job

class User(Model):
    @job
    async def sync(self):
        pass
"""
    value = _kind_hover_value(source, "sync")
    assert '- Queue: `local` (`default` under `Network(scope="network")`)' in value
    assert "- `Network(scopes=...)` can override the queue." in value
    assert "follows Network" not in value


def test_static_method_hover_is_not_an_endpoint() -> None:
    from stackemic.tooling.analysis.hovers import hover_for_position

    source = """\
from stackemic import Model

class User(Model):
    @staticmethod
    def tool(x: int) -> int:
        return x
"""
    reconciled = _reconciled(source)
    hover = hover_for_position(reconciled, 5, 12)
    assert hover is None or "Stackemic endpoint" not in hover["contents"]["value"]


def test_network_method_hover_shows_the_lease() -> None:
    source = """\
from stackemic import Model, network

class User(Model):
    @network(name="inventory.sync", scope="network")
    async def sync(self):
        pass
"""
    value = _kind_hover_value(source, "sync")
    assert value.startswith("### Stackemic @network method `sync`")
    assert "- Lease: `network.inventory.sync`" in value
    assert "- Scope: `'network'`" in value
    assert "Path:" not in value
    assert "HTTP method:" not in value


def test_endpoint_dictionary_key_hover_describes_the_key() -> None:
    from stackemic.tooling.analysis.hovers import hover_for_position

    source = 'api.typer.application(extend={"Task.list": {"command": "x"}})\n'
    reconciled = _reconciled(source)
    column = source.index('"command"') + 2
    hover = hover_for_position(reconciled, 0, column)
    assert hover is not None
    assert hover["contents"]["value"].startswith("`command`:")
    assert hover_for_position(reconciled, 0, 3) is None


def test_watch_method_hover_marks_a_folder_without_its_subfolders() -> None:
    source = """\
from stackemic import Model, watch, Folder

class User(Model):
    @watch(root=Folder("projects", recursive=False))
    def reload(self):
        pass
"""
    value = _kind_hover_value(source, "reload")
    assert "- Watched files: `root=projects/ (direct files only)`" in value


def test_the_model_hover_shows_the_type_of_an_inherited_id() -> None:
    from dataclasses import replace

    from stackemic.tooling.analysis.hovers import model_hover

    source = """\
from stackemic import BaseModel

class User(BaseModel):
    __tablename__ = "users"
    user_id: int
"""
    snapshot = _metadata_snapshot()
    model = snapshot.models["__main__:User"]
    fields = (*model.fields, MetadataField(name="id", type="<class 'uuid.UUID'>"))
    snapshot = replace(snapshot, models={"__main__:User": replace(model, fields=fields)})
    document = reconcile_source_metadata(
        index_source(Path("/tmp/hover.py"), source), snapshot, source_module="__main__"
    )
    user = next(model for model in document.models if model.metadata_name == "User")
    assert "Key `id` · type `UUID`" in model_hover(user, document)["contents"]["value"]
