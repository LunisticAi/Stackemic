# Stackemic graph interface

Stackemic collects each model and endpoint into one graph, `api.config`, and every
transport adapter reads it. Read this before you change the graph or an adapter.

## Inspect the graph

This application has two endpoints:

```python title="app.py"
from stackemic import BaseModel, GET, POST, Session, Stack, Stackemic
from stackemic.databases import SQLite
from stackemic.schema import Integer, Mapped, String, mapped_column

class User(Stack(BaseModel)):
    __tablename__ = "users"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    email: Mapped[str] = mapped_column(String(255), doc="Login address")

    @POST
    def invite(self, email: str, note: str = ""):
        """Invite a user.

        Args:
            note: Text of the invitation.
        """
        Session.add(User(email=email))

    @GET("{user_id}")
    def read(self, user_id: int):
        return Session.get(User, user_id)

api = Stackemic(
    "accounts",
    stacks=[User],
    database=SQLite("accounts.db"),
    mode="dev",
    schema_management={"mode": "bootstrap"},
)
```

Save this read-only script as `inspect_graph.py`:

```python
from app import api

for route in api.config.iter_routes():
    print(route.id)
    print("   ", route.owner, route.method_name, repr(route.doc["summary"]))

graph = api.config
invite = next(route for route in graph.routes if route.method_name == "invite")
print(invite.type_info.parameters)
print(invite.type_info.parameter_descriptions)
print(invite.commit_policy.name, graph.get_handler(invite.id).__qualname__)
print(len(graph.routes), "graph routes,", len(api.routes), "native routes")
```

`python inspect_graph.py` prints these lines:

```text
stack_46720e9d9389:stack_46720e9d9389:app.User:invite:POST:/users/invite
    User invite 'Invite a user.'
stack_46720e9d9389:stack_46720e9d9389:app.User:read:GET:/users/{user_id}
    User read ''
{'email': <class 'str'>, 'note': <class 'str'>}
{'email': 'Login address', 'note': 'Text of the invitation.'}
COMMIT_ON_SUCCESS User.invite
2 graph routes, 7 native routes
```

Do not change `ConfigGraph`, `RouteSpec`, or handler
annotations and defaults while you inspect them. `TypeInfo.to_dict()` renders
annotation strings; it is not executable JSON Schema and not a callable contract.

## Choose the right source



| Source | What it is | Use it for |
| --- | --- | --- |
| `api.config` | The assembled `ConfigGraph` of the application object. | Inspection. |
| `AdapterContext.config` | The same owning graph, handed to one adapter output. | Adapter input. |
| `AdapterContext.routes` | Ordered tuple of the managed `RouteSpec` records for that output. | Adapter input. |
| `api.routes` | The framework-native route list of the ASGI application. It is not the canonical graph. | Never to find endpoints or to build adapter input. |



Adapters never rediscover endpoints from model classes.

## Follow a call from the class to the transport

The graph flows one way:

```text
methods, annotations, decorator metadata, docstrings
                      │ build
                      ▼
               ConfigGraph (api.config)
                      │ AdapterContext.config and .routes
                      ▼
      shared SDK resolves the endpoint selectors
                      │
                      ▼
       adapter builds its native form (CLI, MCP, ...)
                      │ call: public argument names back to originals,
                      ▼       protected values added
              ctx.executor.execute
```

## Query the graph



| Method of `ConfigGraph` | Returns |
| --- | --- |
| `iter_routes()` | Routes in canonical order: scope, owner, path, HTTP method, handler name. |
| `get_route_by_id()` | The `RouteSpec` of one scoped route ID, or `None`. |
| `get_routes_for_owner()` | Every route of one model owner name. |
| `get_handler()` | The live domain handler of a route ID. |
| `iter_jobs()`, `get_job_handler(id)` | Durable job records (`JobSpec`) sorted by ID, and one live handler. |
| `iter_network_tasks()`, `get_network_task_handler(id)` | `@network` records (`NetworkTaskSpec`) sorted by ID, and one live handler. |
| `required_interfaces()` | Names of the interfaces that endpoints or surfaces declare. |
| `to_dict()` | A serializable inspection artifact. |
| `clone()` | An independent deep copy for one consumer. |



The graph holds these records:



| Attribute | Content |
| --- | --- |
| `routes` | `RouteSpec` records, one per managed endpoint. |
| `models` | `ModelSpec` by scoped ID: table, route base, fields, enums, indexes, vector, hotswap, network scope, merged application. |
| `stacks` | `StackSpec` by scoped ID: primary, models, ingestions, Constellations, plugins, surfaces, policy defaults, docs. |
| `jobs` | `JobSpec`: owner, method, Stack, path, schedule key, declared and resolved queue scope. |
| `network_tasks` | `NetworkTaskSpec`: owner, method, task name (unique in one graph), permission, ttl, declared and resolved scope. |
| `network` | Resolved scopes of files and plugin tables, or `None` without `network=`. |
| `interface_surfaces` | Authored interface surface declarations. |
| `config_version`, `generated_at`, `hash` | `2`, build time, configuration hash. |



The job registry is built from `jobs`, and the network task runner from
`network_tasks`.

## Field ownership

`RouteSpec` is the authoritative record of one managed endpoint.



| Field or property of `RouteSpec` | Content |
| --- | --- |
| `id` | Identity: scope, owner model ID, method name, HTTP method, and path. |
| `owner`, `owner_model_id`, `method_name` | Public owner name, scoped model ID, handler name. |
| `path`, `http_method` | Full path with the prefix of the root and the `App` path of a merged application, and the verb. |
| `stack_name`, `stack_scope_id` | Separate owners with one name across composed Stacks. Exact IDs win over names in every selection rule. |
| `name_prefix` | What the root puts before the class names of a merged application. |
| `owner_class`, `stack_class` | The class names in the code, without `name_prefix`. |
| `owner_qualified_name` | `module.qualname` of the owner class, or empty for a route without a class. |
| `handler` | The live callable. Projections read parameter defaults from its signature; the graph does not serialize them. |
| `type_info` | Live `parameters` annotations with `Annotated` constraints, `return_type`, and `parameter_descriptions`. |
| `declares_response_body`, `returns_file` | A return annotation other than `None`; `-> DownloadFile`. |
| `doc` | `summary`, `description`, `tags`, `parameters`, from decorator metadata and the docstring. |
| `doc[interface]` | Presentation override for one interface namespace. |
| `interfaces` | Interface declarations of the endpoint. |
| Adapter projection | Transport dictionaries resolved against the graph; they never write to it. |
| `watchers` | Watcher handles of the decorator. |
| `options` | `RouteOptions`: see the next table. |
| `stream`, `response_status`, `autostart`, `autostart_scope` | Views of the same `options` fields. |
| `policies`, `permissions`, `validation`, `rate_limit`, `idempotency_enabled` | Views of `options.policies`, which owns authorization, validation, and rate limits. |
| `commit_policy` | `COMMIT_ON_SUCCESS`, `RUNTIME_ONLY` (idempotent), or `EXPLICIT_ONLY` (stream, or a verb that does not commit). |





| `RouteOptions` field | Default |
| --- | --- |
| `stream`, `is_async` | `False` |
| `strict_query`, `strict_body` | `True` |
| `policies` | `{}` |
| `cache_ttl`, `response_status`, `max_body_bytes`, `query`, `websocket_message_schema` | `None` |
| `autostart`, `autostart_scope` | `()`, `"application"` |



`application_id` names the merged child that owns the route and is `None` on a
root route. It selects the bindings, context, policies, and namespaces of the
route. `build_config` assigns it from the registered Stack class, and the graph
hash records it.

Composed child applications keep scoped route IDs, so an exact ID selects a
child route.

### Network scopes

`bind_network_scopes` (`runtime/boot/app/network_scopes.py`) is the only writer
of scopes. It runs once at boot on the assembled graph.



| Item | Record on the graph | Scope that `Network(scope="network")` gives |
| --- | --- | --- |
| Model with a table | `ModelSpec.network` | `multi_writer` |
| Vector model | `ModelSpec.network` | `multi_writer` |
| Model without a table | `ModelSpec.network` | `local` |
| Durable job | `JobSpec.queue` | `default` |
| Network task | `NetworkTaskSpec.scope` | `network` |
| Plugin table | `ConfigGraph.network` | `multi_writer` |
| Files in `data` and `roaming` | `ConfigGraph.network` | `multi_writer` |



Each value carries its source: `call`, `override`, `declared`, `mode`, or `no_network`. An
application without `network=` has no scope records. The replication plan, the vector backend, the
file sync, job enqueue, and the schedule loops read the resolved scopes from the graph.

The scope writer and the replication plan find the models with a table through the same function,
`collect_persisted_models`. A model without a table is `local` in both modes. When such a model
declares a network scope, the replication plan refuses it and the application does not start.

## Find where documentation comes from

Documentation is runtime model metadata, never reflected database state or source
comments. A field description never changes the type, constraints, defaults, or
physical table. In each row, the first non-blank source wins:

| Description of | Sources, first wins |
| --- | --- |
| Model field | Column `doc`, column `comment`, `description` of supported `Annotated` metadata. |
| Endpoint parameter | Decorator `doc.parameters`, docstring `Args:`, `description` on the endpoint `Annotated` annotation, description of the bound model field. |

`stackemic.core.contracts.field_docs` extracts field descriptions for the schema,
contract, and typing modules, so no second traversal can diverge.

`stackemic.core.contracts.docs` parses the one `Args:` grammar. `endpoint_type_info`
resolves `TypeInfo.parameter_descriptions` for each original parameter name. The
model field is the binding that also fixes the parameter type (first owner wins).
An absent description stays absent.

Adapters read `route.type_info.parameter_descriptions` and the field descriptions
of the graph models. They never parse docstrings, derive field ownership, or write
descriptions to the graph.

## Override what one surface publishes

A selector string inherits the complete graph contract. A dictionary carries only
overrides, and the layers apply in this order:

```text
graph ─▶ builder access= ─▶ endpoints entry ─▶ common ─▶ extend
```

| Layer | Holds |
| --- | --- |
| graph | Docs, live annotations and defaults, route policies. |
| `access=` | The builder access default, when it is not `inherit`. |
| `endpoints`, `common` | The common endpoint fields. |
| `extend` | The explicitly authored fields of one adapter. |

`access` has one more rule: `"required"` in the builder or in the endpoint fields
wins over `"public"`, so neither opens what the other closes.

Native registration and the Stackemic catalogs derive from the same effective
mapping. The grammar, fields, and merge rules are in
[Endpoint projections](../../user/10-reference/13-endpoint-projections.md). CLI and MCP builders share
one resolver, and neither takes a separate `stacks=` selector. Authorization is
never inferred from names, export attributes, tags, or transport annotations.

Define surfaces after construction and before lifespan startup. They select from
the final graph and never change route ownership.



| Definition | Late definition fails with |
| --- | --- |
| `cli.py` | `Typer application definitions must be completed before serving starts.` |
| `mcp.py` | `FastMCP server definitions must be completed before serving starts.` |
| `webmcp.py` | `WebMCP surfaces must be defined before serving starts.` |
| `clients.py` | `Clients must be defined before serving starts.` |
| Any native adapter export | `Adapter applications must be registered before serving starts.` |



Each MCP definition owns its transport configuration, which is validated before
its target, mounts, clients, and catalog become visible. An application object
without an exported `app.py` does not load a sibling `webmcp.py` or `clients.py`;
an installed application uses its declared entry points.

## Know when the graph changes

| Moment | Graph |
| --- | --- |
| Adapter build | Each output receives it as frozen `AdapterContext` input. |
| Factory refresh | `api.config` holds a new graph. Read the attribute again. |

The graph is live configuration: `RouteSpec.handler`, `type_info`, and signature
defaults point to live callables and annotations. `ConfigGraph.to_dict()` and the
graph hash are serialized artifacts. The hash is a 16-character SHA-256 prefix,
useful to detect a change. Never rebuild live handlers or native schemas from
either.

The graph is assembled during application construction, before adapters build.
Boot then writes the network scopes.

Shared SDK resolvers snapshot the containers that an author supplies and return
frozen records. A projection never changes the graph, handler annotations, or the
author's dictionary. Resolved records have no global cache, and one reusable
selection compiles separately for each application context.

## Avoid these mistakes

An adapter translates the resolved contract into its native form and does
nothing more.

| Owner | Work |
| --- | --- |
| Adapter | Maps public aliases back to the original endpoint names exactly once, injects protected values, calls `ctx.executor.execute`. |
| Core | `Session` binding, payload coercion, policies, transactions, streaming, endpoint invocation, error mapping. |

An adapter cannot own a transaction and cannot bypass the executor.

| Do not | Do this |
| --- | --- |
| Treat `api.routes` or `TypeInfo.to_dict()` output as input. | Read `ctx.config` and `ctx.routes`. |
| Clone a second route registry, or cache resolved endpoint records globally. | Resolve from the context each time. |
| Change the graph after the build. | Change the class and build again. |
| Execute author classes to resolve selectors. | Resolve the strings against the graph. |

## Test a graph change

From the repository root:

```bash
uv run pytest packages/stackemic/tests/unit/test_config_graph.py \
  packages/stackemic/tests/unit/test_graph_interface_documentation.py \
  packages/stackemic/tests/unit/test_endpoint_definitions.py
```

## Next steps

- [Extension SDK reference](../02-extensions/02-sdk-reference.md) for the `AdapterContext`
  and executor contract.
- [Author extensions](../02-extensions/01-author-extensions.md) to build an adapter
  that reads this graph.
