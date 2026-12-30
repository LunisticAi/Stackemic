# FastMCP

## Purpose and ownership

The FastMCP adapter turns Stackemic endpoints into MCP tools, resources, and prompts for agents. Add `FastMCPAdapter()` to the application, then define each server with `api.fastmcp.server(...)`. Agents call the same endpoints, with the same access rules, as HTTP callers.

```text
                                        ┌──▶ in-process   api.mcp.client()
User.create ──▶ api.fastmcp.server ─────┼──▶ HTTP, SSE    /mcp/<server>
(endpoint)      ("client", ...)         └──▶ stdio        stackemic-fastmcp
```

Save this as `app.py`:

```python
import asyncio

from stackemic import BaseModel, POST, Session, Stack, Stackemic
from stackemic.adapters.fastmcp import FastMCPAdapter
from stackemic.databases import SQLite
from stackemic.schema import Integer, Mapped, String, mapped_column

class User(Stack(BaseModel)):
    __tablename__ = "users"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    name: Mapped[str] = mapped_column(String(120), nullable=False)

    @POST
    def create(self, name: str):
        user = User(name=name)
        Session.add(user)
        Session.commit()
        return user

api = Stackemic(
    "mcp-local",
    stacks=[User],
    database=SQLite("mcp-local.db"),
    adapters=[FastMCPAdapter()],
    mode="dev",
    policy_defaults={"auth": {"enabled": False, "required": False}},  # demo only
)
api.fastmcp.server("client", endpoints="User.create", access="public")

async def main() -> None:
    async with api.app.router.lifespan_context(api.app):
        async with api.mcp.client("client") as client:
            print(sorted(tool.name for tool in await client.list_tools()))
            result = await client.call_tool("user_create", {"name": "Ada"})
            print({key: result.structured_content[key] for key in ("id", "name")})

if __name__ == "__main__":
    asyncio.run(main())
```

Run `uv run python app.py`. A startup report line comes first, then:

```text
['user_create']
{'id': 1, 'name': 'Ada'}
```

Before you add authenticated clients, read [Security](../09-operate/02-security.md).

## Install

```bash
uv add stackemic stackemic-fastmcp
```

This also installs `stackemic-fastmcp-relay`, the native program for [stdio sessions](#expose-stdio). The installer picks a prebuilt wheel, so you do not need Rust.

| System | Processors |
| --- | --- |
| Linux, glibc 2.28 or later | x86_64, aarch64 |
| Linux, musl 1.2 or later (for example Alpine) | x86_64, aarch64 |
| macOS | arm64, x86_64 |
| Windows | x86_64 (AMD64), ARM64 |

On a different platform, the app and HTTP work, but stdio stops with "The native MCP relay is not installed" (see [Troubleshooting](../09-operate/08-troubleshooting.md)).

A source checkout builds the relay, and downloads a temporary Rust toolchain if you have none.

## Configure

Put `FastMCPAdapter()` in `adapters=[...]` in `app.py`, and export each server from `mcp.py` next to it. `stackemic init --adapters fastmcp` creates `mcp.py`, the `<name>-mcp` script, and its entry point (see [Publish endpoints through adapters](../03-guides/02-publish-endpoints.md)).

### Export servers from mcp.py

The `tracker` files on this page come from [Design support and admin MCP personas](../02-tutorial/04-mcp.md).

`mcp.py` imports `api` and exports native FastMCP servers. It does not start a server or open the database. Without `endpoints`, every managed endpoint becomes a tool:

```python title="mcp.py (generated)"
from app import api

mcp = api.fastmcp.server()
```

Each tool keeps the access rule of its route: a route that refuses an anonymous HTTP caller refuses the same caller over MCP. To change this, see [Set access per server](#set-access-per-server).

```toml title="pyproject.toml (excerpt)"
[project.scripts]
"tracker-mcp" = "stackemic.adapters.fastmcp.launcher:main"

[project.entry-points."stackemic.adapter-applications"]
"7-tracker.mcp" = "stackemic.runtime.application_service.file_exports:adapter_application"
```

The entry key is `<length of the app name>-<app name>.mcp`, and it loads the variable `mcp`. For a second server in a variable `support`, add `7-tracker.mcp.support`, then run `uv run tracker-mcp --server support`. A suffix names a Python variable and grants no access.

In an editable install, `import mcp` from the project root gives the MCP SDK, not your `mcp.py`.

```bash
uv sync                                   # after you change entry points
uv run fastmcp list --command "uv run tracker-mcp" --json
uv run fastmcp list mcp.py --json         # load the file directly
```

### Builder signature

`api.fastmcp.server(name, endpoints, ...)` takes these arguments. All after `endpoints` are keyword-only.

| Parameter | Default | What it controls |
| --- | --- | --- |
| `name` | the `Stackemic` name | Server identity: letters, digits, `.`, `_`, `-`; not `.` or `..` |
| `endpoints` | all | Which endpoints become tools, resources, or prompts |
| `access` | `"inherit"` | [Who may call](#set-access-per-server) |
| `auth`, `allow_anonymous` | `None`, `False` | [Token check at the connection](#set-access-per-server) |
| `installed_auth` | `"application-context"` | How installed stdio identifies the caller |
| `transports`, `mount` | all four, `"/mcp"` | [How agents connect](#connect-agents) |
| `tool_content` | `MCPToolContentPolicy()` | [Tool result encoding and snapshots](#compact-tool-results) |
| `workspace_roots`, `session_state_store` | `()`, process memory | [Workspaces and state](#session-state-scope) |

It also takes `common`, `extend`, launch settings, and FastMCP keywords such as `instructions`.
`FastMCPAdapter()` takes no options. Define all servers before the app starts. Full rules: [Endpoint projections](../10-reference/13-endpoint-projections.md), section "`api.fastmcp.server(...)`".

### Selecting endpoints

| `endpoints` value | Result |
| --- | --- |
| omitted | Every managed endpoint is a tool |
| `"Task.post"`, a list, or a mapping of selector to options | Exactly these endpoints |
| `"Task.*"`, `"<Factory>.*"`, `"*"` | A Stack, a Factory, or the app; only `{}` as options |
| `[]` or `{}` | No components |

An exact entry overrides an expansion. Unknown, ambiguous, or repeated selectors, WebSocket routes, and file routes (`-> DownloadFile`) fail before the server is published. Full rules: [Endpoint projections](../10-reference/13-endpoint-projections.md), section "Selection grammar".

### Endpoint dictionaries

A dictionary carries only what differs for agents:

```python title="mcp.py (dictionary example)"
from app import api

mcp = api.fastmcp.server(
    endpoints=[
        "Task.post",
        {"Task.read": {"name": "task-detail", "resource": "tracker://tasks/{id}"}},
    ],
)
```

Here `Task.read` is a `@GET("{id}")` method. These fields work on every surface:

| Field | Effect |
| --- | --- |
| `name` | Tool, resource, or prompt name |
| `summary`, `description` | Replace inherited text; `{"append": text}` adds; `""` clears |
| `tags` | Add catalog tags |
| `enabled` | `False` keeps a catalog entry that agents cannot call |
| `access` | `inherit`, `required`, or `public` |
| `arguments` | Per-parameter overrides, keyed by the original name |

Only MCP accepts these:

| Field | Effect |
| --- | --- |
| `resource` | Publish a resource; `{argument}` in the URI makes a template |
| `prompt` | `True` publishes a prompt instead of a tool |
| `tool` | `True` keeps the tool beside a resource or prompt |
| `mime_type` | Resource content type |
| `tool_content` | Result policy for this tool |
| `title` | Display label |
| `annotations`, `app`, `icons`, `meta`, `output_schema`, `timeout`, `version`, `auth`, ... | FastMCP registration keywords; nested dictionaries and lists work |

`app={"resourceUri": "ui://task-card.html"}` links a tool to a UI card: the tool list carries `_meta.ui.resourceUri`.

The fields of one `arguments` entry:

| Field | Effect |
| --- | --- |
| `name` | Public alias |
| `description` | Replace the parameter description |
| `default` | New default, checked against the annotation |
| `hidden` | `True` removes it from the schema; needs a default |
| `default_factory` | Zero-argument callable for a hidden parameter |

A CLI-only field here fails and names the key. Full rules: [Endpoint projections](../10-reference/13-endpoint-projections.md), sections "Common endpoint fields", "Argument overrides", and "MCP endpoint fields".

### Shared common and extend layers

Pass `common=` to both `api.fastmcp.server` and `api.typer.application` to write shared fields once. `extend=` adds MCP fields. The order is graph, `endpoints` entry, `common`, `extend`.

Full rules: [Endpoint projections](../10-reference/13-endpoint-projections.md), section "Shared common dictionary".

### Where descriptions come from

| Agent sees | Comes from |
| --- | --- |
| Tool description | Method docstring |
| Input description | Field `doc=` or the `Args:` entry |
| Server `instructions` | Docstrings of the Stacks that own the selected endpoints |

Pass `instructions="..."` to replace them, or `instructions=None` to publish none.

Parameter types, defaults, required flags, and `__enums__` values reach the input schema.

Full rules: [Endpoint projections](../10-reference/13-endpoint-projections.md), sections "Documentation ownership and precedence" and "Server instructions".

### Idempotent endpoints

A tool of an endpoint that declares `idempotency` has one more required argument,
`idempotency_key`. The adapter removes it before the endpoint runs:

- Send a new UUID for each new change.
- To retry a call with no result, send the same key and arguments. The change is applied once,
  and the result metadata has `stackemic.idempotency_replayed: true`.
- The same key with other arguments gives the tool error `idempotency_key_conflict`.
- No key gives `idempotency_key_required`. A key over 255 characters gives
  `idempotency_key_too_long`.
- The `Idempotency-Key` header of the MCP connection is ignored.
- An endpoint parameter named `idempotency_key` stops the server definition. Rename it with
  `"arguments": {"idempotency_key": {"name": "request_key"}}`.

Add to `User`, and add `"User.invite"` to the `client` endpoints:

```python
    @POST(idempotency={"scope": "application"})  # anonymous callers can use it
    def invite(self, name):
        user = User(name=name)
        Session.add(user)
        Session.flush()
        return {"name": user.name}
```

Call it twice with one key:

```python
args = {"name": "Grace", "idempotency_key": "4be1"}
for _ in range(2):
    r = await client.call_tool("user_invite", args)
    print(r.structured_content, r.meta.get("stackemic"))
```

```text
{'name': 'Grace'} None
{'name': 'Grace'} {'idempotency_replayed': True}
```

The scope and key lifetime are on [Idempotency](../07-plugins/05-idempotency.md).

### Tool names

- Without a `name`, a tool or prompt is `<owner>_<method>`. The owner is lowercased, not
  split: `Task.post` is `task_post`, `AdminJob.list` is `adminjob_list`.
- In a `name`, MCP changes each dot and hyphen to `_`. The CLI reads a dot as a command
  level: `tasks.create` is the command `tasks create` and the tool `tasks_create`.
- Two endpoints with one published name stop the definition: `Duplicate MCP tool identity`.
- A name should start with a letter and have at most 32 characters. Other names publish with
  an `MCPNameWarning` at the `api.fastmcp.server(...)` line; the editor shows
  `STACKEMIC_MCP_NAME_NOT_PORTABLE`. To fail tests or CI, run with
  `-W error::stackemic.adapters.fastmcp.MCPNameWarning`.
- `stackemic mcp setup` registers a server as `<app>-<server>`, with `-dev` added for a
  source checkout. It warns when the key is over 25 characters or contains a dot.

The limits come from the clients. A 25-character key and a 32-character name pass every row:

| Client or API | Name the model receives | Rule |
| --- | --- | --- |
| Claude Code, Codex | `mcp__<key>__<tool>` | letters, digits, `_`, `-`; 64 characters |
| Antigravity | `mcp_<key>_<tool>` | letters, digits, `_`, `-`; 64 characters |
| Cursor | `<key>` and `<tool>` | 60 characters together |
| Gemini models | `<tool>` | starts with a letter or `_` |
| Bedrock with Nova models | `<tool>` | letters, digits, `_` |

The sections below restrict the tool set, publish resources and prompts, and add servers.
They continue [Design support and admin MCP personas](../02-tutorial/04-mcp.md) from its first inherited `mcp.py`,
before it adds `Task.read`. Keep the installed `tracker-mcp` script.

Register `FastMCPAdapter()` once, on the one `Stackemic(...)` application in `app.py`. Export
servers from `mcp.py`. Do not create a second endpoint graph. For parameters, selector
grammar, and fields, see [Endpoint projections](../10-reference/13-endpoint-projections.md).

After each edit to `mcp.py`, press `Ctrl+C`, then restart. Run `uv sync` first if an export name changed.

```bash
uv run stackemic runtime stop tracker
uv run tracker-serve
```

## Select tools with strings

Replace `mcp.py`:

```python title="mcp.py"
from app import api

mcp = api.fastmcp.server(endpoints=["Task.post", "Task.get"])
```

The list is exhaustive: only creation and listing are tools. Each string inherits the
name, input schema, descriptions, defaults, and policies.

```bash
uv run fastmcp list --command "uv run tracker-mcp" --json
```

To keep every tool and rename one, combine `"*"` with an exact override:

```python title="mcp.py"
from app import api

mcp = api.fastmcp.server(
    endpoints=["*", {"Task.post": {"name": "tasks.create"}}],
)
```

The tools are now `task_get`, `tasks_create`, and `task_complete`.

## Expose data as a resource

A tool is an operation that an agent calls. A resource is data that an agent reads at a URI.
A URI with `{id}` makes a resource template; without placeholders, a fixed resource. Each
required exposed argument needs a placeholder. A resource or prompt replaces the tool unless
`"tool": True`.

```python title="mcp.py"
from app import api

mcp = api.fastmcp.server(
    endpoints=[
        "Task.post",
        {
            "Task.get": {
                "resource": "tracker://tasks",
                "arguments": {"done": {"hidden": True, "default": None}},
            },
        },
    ],
)
```

The hidden `done` argument fixes the resource to all tasks. Arguments use the original
parameter names. Never use a hidden argument to bypass authorization. Restart, then read:

```bash
uv run fastmcp call --command "uv run tracker-mcp" \
  --target tracker://tasks --json
```

With one task saved, the read returns (timestamps differ):

```json
[
  {
    "uri": "tracker://tasks",
    "mimeType": "text/plain",
    "text": "[{\"id\": 1, \"title\": \"Buy oat milk\", \"done\": false, \"created_at\": \"2026-12-23T15:25:43.097557\", \"updated_at\": \"2026-12-23T15:25:43.097563\"}]"
  }
]
```

To keep the list tool beside the resource, add `"tool": True`:

```python title="mcp.py"
from app import api

mcp = api.fastmcp.server(
    endpoints={
        "Task.get": {
            "tool": True,
            "resource": "tracker://tasks",
            "arguments": {"done": {"hidden": True, "default": None}},
        },
    },
)
```

The server has one tool, `task_get()`, and one resource, `tracker://tasks`.

## Add a native prompt

A prompt returns instructions; it does no work. The export is a FastMCP object, so add this below `mcp = ...` in the `mcp.py` of the resource example:

```python
@mcp.prompt(name="review-tasks", description="Review the current task list.")
def review_tasks() -> str:
    return "Read tracker://tasks. Summarize unfinished tasks and suggest the next task."
```

```bash
uv run fastmcp call --command "uv run tracker-mcp" \
  --target review-tasks --prompt --json
```

```json
{
  "description": "Review the current task list.",
  "messages": [
    {
      "role": "user",
      "content": {
        "type": "text",
        "text": "Read tracker://tasks. Summarize unfinished tasks and suggest the next task."
      }
    }
  ]
}
```

A prompt returns text only; the client decides to read the resource. Native FastMCP
components (`@mcp.prompt`, `@mcp.tool`, providers, mounts, transforms) are not managed
endpoints and get no endpoint policy or access rules. See
[Endpoint projections](../10-reference/13-endpoint-projections.md) for component selection.

Inspect each named server:

```bash
uv run fastmcp list --command "uv run tracker-mcp --server support" --json
```

Then check tools, resources, templates, and prompts, and call one permitted endpoint.
An excluded tool must be absent.

An `access="required"` operation rejects anonymous calls. Configure an authenticator
([Policies](../06-capabilities/06-request-policies.md)). Installed stdio takes application
headers from `STACKEMIC_APPLICATION_CONTEXT_FILE` or `STACKEMIC_APPLICATION_CONTEXT_FD`.
Never put credentials into arguments, URLs, or generated metadata.

Publication fails for an
unsupported component option, for `role`, `roles`, `uri`, or `uri_template`, and for an
unknown argument name.

## Serve several personas

Define one server for each agent audience. In the first `app.py`, add a second Stack and two servers.

```python
class AdminJob(Stack(BaseModel)):
    __tablename__ = "admin_jobs"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)

    @GET
    def list(self):
        return Session.query(AdminJob).all()

# stacks=[User, AdminJob], and in place of the old server:
api.fastmcp.server("client", endpoints="User.create", access="public")
api.fastmcp.server("admin", endpoints="AdminJob.*", access="required")
```

`client` has `user_create` and `admin` has `adminjob_list`. Over HTTP, an anonymous client gets `401` from `/mcp/admin` and cannot list its tools. Over stdio, an anonymous call of `adminjob_list` fails with this error:

`list failed with status 403: mcp_auth_context_missing: FastMCP auth is required but no request headers/context were provided.`

`GET` comes from `stackemic`. A class that is not in `stacks=[...]` adds no tool. A second server with the same name fails.

### Serve the servers of a merged application

When you compose a child with `apps=[...]`, the root serves the servers of the child too. `App(child, mcp=...)` renames them or leaves them out. The declaration does not change: selectors and tool names stay those of the child.

```text
billing.fastmcp.server("agent", endpoints="Invoice.*")
        │
        ▼  Stackemic("shop", apps=[App(billing, mcp={"agent": "billing-agent"})])
/mcp/billing-agent   tools: invoice_list, invoice_create
```

Without a name, `api.fastmcp.run()` starts the only server that the root itself declares. The full rules are in [Application Composition](../05-composition/06-application-composition.md).

### Set access per server

| `access` | Effect |
| --- | --- |
| `"inherit"` (default) | Each endpoint keeps its own policy, roles, and permissions. Endpoint `access` fields apply |
| `"public"` | Anonymous callers can use every selected endpoint, writes included. An endpoint or component with `access="required"` stays closed |
| `"required"` | All components need auth |

Over HTTP, a server with `access="required"` or `auth=` checks the caller before MCP starts. A refused caller gets `401`, so it knows that it must sign in, and it sees no tool name and no schema:

```text
request ──▶ caller identified? ──no──▶ 401 + WWW-Authenticate
                  │yes
                  ▼
             MCP session ──▶ tools/list, tools/call ──▶ auth policy of the endpoint ──▶ run, or 403
```

This covers each request: `initialize`, the list of tools, each tool call and the SSE stream. An app with no authenticator refuses every HTTP caller of that server.

One MCP session sends many HTTP requests with the same headers, so this check runs many times for one credential:

- With the Auth plugin, the token or the API key identifies the caller. Your `auth_policy` does not run at the connection. It runs once for each tool call, so it can hold state, such as a list of used assertions.
- Without a user from the Auth plugin, your `auth_policy` identifies the caller. It then runs on each HTTP request and again for the tool call, so it must accept the same credential each time.

With `auth=`, the provider decides at the connection instead. `auth=` takes `OAuthIssuer(issuer=..., jwks_uri=...)` or a FastMCP auth provider. With `"inherit"` and no `auth`, anonymous clients can list the tools, and each call follows the policy of its endpoint.

With `public_origin` set, such an open server does not start: choose `"required"`, `auth=`, `"public"`, or `allow_anonymous=True`. A `JWTVerifier` with no `audience` is refused too. For the server of a merged application, the `public_origin` of the root decides.

`"required"` always wins: a public server does not open an endpoint that sets `"required"`, and an endpoint cannot open a server that sets `"required"`. When `"public"` opens routes that the HTTP API closes, the startup report warns with `mcp_opens_routes` and names them.

Other values, also `None` and `""`, fail. Protected tools, resources, templates, and prompts reject anonymous calls.

`installed_auth` says how installed stdio gets a principal:

| `installed_auth` | Effect |
| --- | --- |
| `"application-context"` (default) | Sends your application headers through the normal auth policy |
| `"runtime-capability"` | Your auth policy may accept `runtime_invocation_capability(request)`; you must map it to a principal yourself |

A server whose selected components are all public needs no credentials when installed. The runtime token is consumed at the private boundary and is never an endpoint bearer.

## Compact tool results

A result above 32 KiB (`threshold_bytes`) is split: the agent gets a small view and a link. Add to `User`, and select `"User.export"` on `client`:

```python
    @GET
    def export(self):
        return [{"id": i, "name": f"row-{i}"} for i in range(1, 5001)]
```

```python
r = await client.call_tool("user_export", {})
print([type(c).__name__ for c in r.content])
sc = r.structured_content
print(sorted(sc))
print(sc["kind"], sc["root"][0])
link = str(r.content[1].uri)
page = await client.read_resource(link + "?path=&page=2&page_size=2")
print(page[0].text)
```

```text
['TextContent', 'ResourceLink']
['kind', 'pagination', 'resource', 'root', 'snapshot_id', 'version']
stackemic.tool_result_snapshot {'type': 'object', 'count': 2, 'path': '/0'}
kind: stackemic.tool_result_snapshot_read
version: 1
snapshot_id: rs_AW4Qo8ddNp9z2nbjaogwCxF3
path: ""
value[2]{type,count,path,resource_uri}:
  object,2,/2,"stackemic://tool-results/rs_AW4Qo8ddNp9z2nbjaogwCxF3?path=%2F2"
  object,2,/3,"stackemic://tool-results/rs_AW4Qo8ddNp9z2nbjaogwCxF3?path=%2F3"
pagination:
  page: 2
  page_size: 2
  total: 5000
  pages: 2500
  has_next: true
  has_previous: true
links:
  previous: "stackemic://tool-results/rs_AW4Qo8ddNp9z2nbjaogwCxF3?page_size=2"
  next: "stackemic://tool-results/rs_AW4Qo8ddNp9z2nbjaogwCxF3?page=3&page_size=2"
```

```text
result ──▶ small? ──yes──▶ inline: structuredContent + one text block
              │
              no
              ▼
      snapshot on the server ──▶ small view + ResourceLink
      agent ──resources/read (path, page, page_size)──▶ one part
```

The first view holds small values and type summaries, so it can still exceed the threshold. `path` is an RFC 6901 JSON Pointer. The reader is a resource template, so the tool list stays your own. It is Stackemic infrastructure, not an endpoint.

### Result policy fields

Pass `MCPToolContentPolicy(...)` or a mapping as `tool_content`. Import it from `stackemic.adapters.fastmcp`. A `*` marks the keys that one tool can override.

| Field | Default | Effect |
| --- | --- | --- |
| `encoding` * | `"toon"` | Text format; `"json"` also works. TOON falls back to compact JSON |
| `decomposition` * | `"adaptive"` | `"adaptive"` splits above the threshold, `"always"` splits results of any size, `"never"` keeps all inline |
| `threshold_bytes` * | `32768` | Size that starts splitting |
| `object_page_size` * | `50` | Object keys per page |
| `array_page_size` * | `50` | Array items per page |
| `snapshot_ttl_seconds` * | `600` | Snapshot lifetime |
| `max_snapshots` | `128` | Snapshots kept per server |
| `max_snapshot_bytes` | `16777216` | Largest snapshot; not above the total |
| `max_total_snapshot_bytes` | `67108864` | All snapshots together |
| `snapshot_uri_template` | `stackemic://tool-results/{snapshot_id}{?path,page,page_size}` | Needs `://`, one `{snapshot_id}`, and that ending |

Integer fields must be positive. Override one tool in its endpoint dictionary:

```python
api.fastmcp.server("client", endpoints=[
    {"User.export": {"tool_content": {"encoding": "json", "array_page_size": 25}}},
])
```

### When results stay inline

- The principal is the subject that the auth provider verified. Without a subject, such as with a Stackemic JWT, each new token starts with no snapshots.
- Protocols older than `2025-06-18`, and callers with no stable session or principal, get the full result.
- JSON keeps integers above 64 bits.
- Inline non-object results arrive as `{"result": ...}`.
- Typed endpoints publish an output schema. A tool that can split also accepts the small view in it, so generated clients may show a union type.
- If a program needs the exact schema and value in `structuredContent`, set `decomposition="never"`.
- With `"never"` on the server or every tool, there is no snapshot template.

Snapshots can expire, be evicted, or vanish at restart. Only the same MCP session or principal can read one.

## Connect agents

Each server has one name and several ways to connect:

| Transport | Address | Get it with |
| --- | --- | --- |
| `in-process` | Python object | `api.mcp.client(name)` |
| `streamable-http` | `<base>/mcp/<name>` | `api.mcp.url(name, base_url=...)` |
| `sse` | `<base>/mcp/<name>/sse` | `api.mcp.url(name, transport="sse", base_url=...)` |
| `stdio` | `stackemic-fastmcp --app <app> --server <name>` | `api.mcp.command(name, app_ref=<app>)` |

`app_ref` is the installed application name, for example `"shop"`, not an import path.

Limit a server with `transports=`, and move it with `mount=`:

```python
api.fastmcp.server("local", transports=("in-process", "stdio"))
api.fastmcp.server("web", transports=("streamable-http", "sse"), mount="/agents")
# web: /agents/web and /agents/web/sse
```

### Expose streamable HTTP

Run the app with its normal ASGI server. With the two persona servers, get the client entries:

```python
entries = api.mcp.config(base_url="http://localhost:8000")["mcpServers"]
for name, entry in entries.items():
    print(name, entry["auth"], entry["installed_auth"], entry["url"])
```

```text
mcp-local-client public public http://localhost:8000/mcp/client
mcp-local-admin required application-context http://localhost:8000/mcp/admin
```

Each entry also has `transport`, `routes`, and `path`. A stdio entry has `command` and no `url` or `path`. The whole result is `{"mcpServers": {...}}`, keyed `<app>-<server>`. Add `transport="sse"` for SSE. Every server must have the requested transport.

HTTP checks the `Host` and `Origin` headers: a foreign host gets `421`. A body over `Stackemic(max_body_bytes=...)` (default 1 MiB) gets `413`. A server behind a public domain names it once, for every route:

```python
api = Stackemic("shop", stacks=[Article], public_origin="https://shop.example.com")
```

`host_origin_protection` or `allowed_hosts` in `http_app_options` replaces this rule for one server. For OAuth sign-in and a listener that serves only MCP, see [Serve remote MCP clients](../03-guides/06-remote-mcp.md).

### Launch a server yourself

```python
api.fastmcp.run("support")                 # blocking; stdio if configured
await api.fastmcp.run_async("support")     # inside an async host
asgi = api.fastmcp.http_app("support")     # you own the ASGI server
public = api.fastmcp.public_app("support") # only these servers and their OAuth metadata
```

`support` is one of your server names, and `host` and `port` apply to HTTP. Pass `transport=` when the choice is ambiguous; `in-process` cannot be launched. The FastMCP CLI also works on the export:

```bash
fastmcp inspect mcp.py:support
fastmcp run mcp.py:support
fastmcp install mcp-json mcp.py:support --with-editable .
```

Each launch starts application resources before the first call and cleans them up on exit. Servers in one process share the executor, database, and app instance. Separate processes share only the database; installed launchers join one runtime.

### Expose stdio

An MCP host launches the installed relay as a subprocess. The relay joins the app runtime and never rebuilds the application.

MCP tools run in the shared runtime and see the runtime environment, not the
environment of the MCP client. Put the variables that a tool needs in a private
`KEY=VALUE` file and give it to `stackemic mcp setup --environment-file PATH`: the
runtime reads the file at each start.

```text
shell that starts the runtime ──environment──▶ app runtime ──▶ MCP tool
MCP client environment        ──not passed──▶
```

| What you see after the setup | Cause | Fix |
| --- | --- | --- |
| Each call is refused | The credential expired, or the password of the user changed | `stackemic mcp setup APP --renew` |
| A tool misses a variable | The runtime has no environment file | `stackemic mcp setup APP --environment-file PATH` |
| A new value has no effect | The app still runs with its old variables | `stackemic runtime stop APP` |
| The app does not start and names the environment file | The file moved or others can read it | Restore it with mode 600, or run `stackemic mcp setup APP --no-environment-file` |



**Start.** `<app>-mcp` and `stackemic-fastmcp` both run the native relay, one
relay process for each MCP client session.

```text
MCP client ──stdio──▶ stackemic-fastmcp (native relay) ──HTTP──▶ app runtime
                              │
                              ├─ saved target is current: connect at once
                              │
                              └─ no current target, or the runtime refuses it:
                                 short Python resolver, which saves the target
```



The relay uses an authenticated private loopback channel; the normal `/mcp/<server>` mount still needs application auth.

The relay keeps one runtime target for the session. On Linux and macOS, a session that joins a running app does not run the resolver. The resolver saves its target in the Stackemic cache of the OS user, and the next relay uses it after these checks:

| Check | When it fails |
| --- | --- |
| The installed files, the interpreter, and the application context file have the same size, time, and identity on disk | The resolver runs |
| The runtime answers and confirms that it is the same runtime | The resolver runs |

So the first session after an install, an upgrade, or a runtime restart runs the resolver, and the next sessions connect at once. The first start of an app can write files into its environment, such as compiled Python files. Then the second session runs the resolver too. The saved target holds no runtime token and no application credential. On Windows, and with `STACKEMIC_APPLICATION_CONTEXT_FD`, each session runs the resolver.

During a session, the relay resolves a new runtime target only when the runtime refuses the current one: the runtime restarted, the runtime token changed, or the installed app changed. It then replays the handshake and sends the message once more.

- Caller-supplied application credentials, client identity, roots, workspace, and request ID stay fixed for the session.
- Credentials never appear in the arguments or environment of the relay.
- If the server disappears or its authentication contract changes, the call fails with a JSON-RPC error without credentials.

### Give a protected server credentials

`stackemic mcp setup` creates the credential file and writes only its path into the agent entry. A service without an agent can give the headers itself. Write a private file and point `STACKEMIC_APPLICATION_CONTEXT_FILE` to it, or pass an inherited `STACKEMIC_APPLICATION_CONTEXT_FD`:

```json
{
  "headers": {"Authorization": "Bearer <application credential>"},
  "request_id": "agent-request-42"
}
```

Without headers, a protected server fails before the relay starts. Never put the runtime-control token or application credential in the command, URL, host config, or metadata.

### Give the servers to your agents

One command registers each server of an application in your coding agents:

```bash
stackemic mcp setup          # the checkout in this folder
stackemic mcp setup shop     # an installed app
```

```mermaid
flowchart LR
  app["Your application"] -->|"stackemic mcp setup"| cred["Private credential file (mode 600)"]
  cred --> entry["Entry in each coding agent"]
  entry -->|"starts"| relay["MCP relay"]
  relay -->|"reads the file"| cred
  relay --> runtime["App runtime"]
```

The command shows the plan first: the credential of each closed server and each entry that it creates. It asks which agents, and which account the agents act as. `--yes` runs without questions.

**A deployed application.** `--url` writes HTTP entries. It creates no credential: the remote server has its own users. A closed server gets a header that refers to a variable, so no token is written.

```bash
stackemic mcp setup shop --url https://shop.example.com
```

**Your own credential.** Use `credential=` when the application does not use the Auth plugin, or when it has tenants. The function receives the account that `--user` names (`None` without it) and returns the headers:

```python
def agent_headers(account: str | None) -> dict[str, str]:
    return {"Authorization": f"Bearer {issue_token(account)}"}  # issue_token is yours

api.fastmcp.server("support", credential=agent_headers)
```

> **Note:** Without the Auth plugin and without `credential=`, the command refuses a closed server. `access="public"` opens the server instead.

To install an app from its project folder first:

```bash
stackemic tool mcp install . --server support
```

`install` builds a wheel and installs the whole app as one isolated uv tool. It does not touch any agent. It refuses to replace an existing tool or script; see [Adapter output contracts](../10-reference/14-adapter-outputs.md).

| Command | Does |
| --- | --- |
| `stackemic tool mcp install . [--server S]` | Install; omit `--server` only with one export |
| `stackemic tool mcp servers APP` | List server names |
| `stackemic tool mcp inspect APP S` | Print tools, resources, prompts as JSON |
| `stackemic tool mcp serve APP S` | Serve one server over stdio |
| `stackemic mcp serve APP --server S [--transport stdio]` | Run a server over stdio |
| `stackemic mcp setup [APP]` | Add the entries to your agents |
| `stackemic mcp config [APP] --host H [--url U]` | Print the entries for one agent; writes nothing |
| `stackemic mcp remove [APP]` | Remove the entries and credentials |

`setup`, `config`, and `remove` need the setup library: `uv tool install 'stackemic-core[setup]'`. Without `APP`, they use the checkout in this folder.

| Option of `setup` | Effect |
| --- | --- |
| `--agents IDS` | Choose the coding agents (the ids of the next table) |
| `--user ACCOUNT` | Account of the application that the agents act as |
| `--renew` | Replace each credential |
| `--url BASE_URL` | HTTP entries of a deployed app. Not with `--user`, `--renew`, `--profile`, or an environment file option |
| `--profile NAME` | Supervised runtime profile of the installed app (also for `config`) |
| `--environment-file PATH`, `--no-environment-file` | Set or forget the file that the app reads at each start |
| `--yes`, `--dry-run`, `--json` | No questions; show the plan only; print one JSON result |

| `--host` or `--agents` id | Agent | Entry shape (`command`, `args`, `env` unless stated) |
| --- | --- | --- |
| `claude` | Claude Code | `mcpServers.<name>`, also `type` |
| `codex` | Codex | TOML table per server in `config.toml` |
| `opencode` | OpenCode | `mcp.servers.<name>`: `type: local`, `command` list, `environment` |
| `copilot` | GitHub Copilot (VS Code) | `mcpServers.<name>`, also `type` |
| `pi`, `cursor`, `antigravity`, `kiro` | Pi, Cursor, Antigravity, Kiro | `mcpServers.<name>` |
| `devin`, `cline`, `junie` | Devin (Windsurf), Cline CLI, Junie | `mcpServers.<name>` |
| `amp` | Amp | `amp.mcpServers.<name>` in `settings.json` |
| `zed` | Zed | `context_servers.<name>` in `settings.json` |

## Verify

### Use in-process from Python

The server needs `"in-process"` in `transports`. No HTTP server runs.

```python
async with api.mcp.client("client") as client:
    result = await client.call_tool("user_create", {"name": "Ada"})
```

The client uses the newest protocol. Pin it to test both:

```python
for protocol in ("modern", "legacy"):   # 2026-07-28, handshake
    async with api.mcp.client("client", protocol=protocol) as client:
        await client.call_tool("user_create", {"name": "Ada"})
```

Passing both `protocol` and the FastMCP `mode` option fails. `ping` exists only on `"legacy"`. A test `httpx_client_factory` for an HTTP transport builds an `httpx2.AsyncClient`.

### Inspect the defined servers

| Call | Returns |
| --- | --- |
| `api.mcp.names()` | `('client', 'admin')` |
| `api.mcp.generated_clients()` | Mapping of name to server, auth, routes, transports |
| `api.mcp.server(name)` | The FastMCP server |
| `api.mcp.client(name)` | A client bound to it |
| `api.mcp.url(...)`, `.command(...)`, `.config(...)` | Connection values |

An unknown name raises `KeyError`: `Unknown FastMCP client 'nope'. Available clients: client, admin.` An unknown transport names the available ones.

Use `api.mcp`, not `runtime.outputs[...]` internals. Inspection through the server includes native components; Stackemic catalog and DevTools records cover managed ones only (`catalog_scope="managed"`). A native component that reuses a managed identity fails, and no component can be added after startup.

### Read the adapter documentation JSON

FastMCP adds one `AdapterDocument` v1 to DevTools ([Use developer tools](../06-capabilities/13-developer-tools.md)). Each managed component has one entity per server and role. This shortened, valid example has `Catalog.list` as tool and prompt on `support`:

~~~json title="AdapterDocument v1"
{
  "version": 1, "output_name": "fastmcp", "adapter_name": "fastmcp", "title": "FastMCP",
  "description": "Native MCP components registered by named Stackemic FastMCP servers.",
  "status": "configured", "catalog_scope": "managed",
  "packages": [
    {"distribution": "fastmcp", "version_specifier": ">=4.1.8,<5"},
    {"distribution": "httpx2", "version_specifier": ">=2.16.0,<3"},
    {"distribution": "starlette", "version_specifier": ">=1.10.0,<2"},
    {"distribution": "sse-starlette", "version_specifier": ">=3.7.0,<4"},
    {"distribution": "stackemic-core", "version_specifier": ">=0.3,<0.4"},
    {"distribution": "stackemic-fastmcp-relay", "version_specifier": ">=2,<3"},
    {"distribution": "toon-format", "version_specifier": ">=1.2.0,<2"}
  ],
  "requirements": [],
  "surfaces": [
    {"id": "[\"fastmcp\",\"support\"]", "name": "support", "interface": "MCP",
     "description": "Catalog items.", "status": "configured",
     "transports": [{"kind": "streamable-http", "path": "/agents/support",
       "url_template": "{base_url}/agents/support", "command_template": null}],
     "requirements": [],
     "entity_ids": ["[\"fastmcp\",\"support\",\"mcp.prompt\",\"catalog_list\"]",
       "[\"fastmcp\",\"support\",\"mcp.tool\",\"catalog_list\"]"]},
    {"id": "[\"fastmcp\",\"operations\"]", "name": "operations", "interface": "MCP",
     "description": "Managed FastMCP server 'operations'.", "status": "configured",
     "transports": [{"kind": "stdio", "path": null, "url_template": null,
       "command_template": "stackemic-fastmcp --app {app_ref} --server operations"}],
     "requirements": [],
     "entity_ids": ["[\"fastmcp\",\"operations\",\"mcp.tool\",\"jobs_list\"]"]}
  ],
  "entities": [
    {"id": "[\"fastmcp\",\"support\",\"mcp.tool\",\"catalog_list\"]",
     "surface_id": "[\"fastmcp\",\"support\"]", "route_id": "route:Catalog.list",
     "kind": "mcp.tool", "origin": "endpoint", "name": "catalog_list", "title": "Catalog List",
     "description": "List catalog items by category.", "enabled": true, "requirements": [],
     "input_schema": {"type": "object", "properties": {"category": {"type": "string"}},
       "required": ["category"], "additionalProperties": false},
     "output_schema": null, "schema_source": "native",
     "native_contract": {"name": "catalog_list", "inputSchema": {"type": "object"}}, "examples": []},
    {"id": "[\"fastmcp\",\"support\",\"mcp.prompt\",\"catalog_list\"]",
     "surface_id": "[\"fastmcp\",\"support\"]", "route_id": "route:Catalog.list",
     "kind": "mcp.prompt", "origin": "endpoint", "name": "catalog_list", "title": null,
     "description": "List catalog items by category.", "enabled": true, "requirements": [],
     "input_schema": null, "output_schema": null, "schema_source": "none",
     "native_contract": {"name": "catalog_list"}, "examples": []},
    {"id": "[\"fastmcp\",\"operations\",\"mcp.tool\",\"jobs_list\"]",
     "surface_id": "[\"fastmcp\",\"operations\"]", "route_id": "route:Jobs.list",
     "kind": "mcp.tool", "origin": "endpoint", "name": "jobs_list", "title": "Jobs List",
     "description": "", "enabled": true, "requirements": [],
     "input_schema": {"type": "object", "properties": {}, "additionalProperties": false},
     "output_schema": null, "schema_source": "native",
     "native_contract": {"name": "jobs_list", "inputSchema": {"type": "object"}}, "examples": []}
  ]
}
~~~

Input schemas stay native, with their local `$ref` and `$defs`. A real document also lists server requirements (auth policy, transports, session state scope) and the snapshot resource-template entity.

## Read the MCP context in an endpoint

`self.plugins.mcp` holds the MCP facts of the current call. (`self.ctx` stays yours.) It exists only on MCP calls: if HTTP also serves the endpoint, test `"mcp" in self.plugins` first. Add to `User` and select `"User.whoami"`:

```python
    @GET
    async def whoami(self):
        mcp = self.plugins.mcp
        return {"client": mcp.client_name, "tool": mcp.callable.name, "scope": mcp.session.scope}
```

```text
{'client': 'client', 'tool': 'user_whoami', 'scope': 'process'}
```

| `self.plugins.mcp.` | Value |
| --- | --- |
| `enabled` | `True` |
| `client_name`, `client_id` | Server name, and the client ID if sent |
| `transport`, `url` | Transport (`"mcp"` in-process) and URL (`mcp://local` in-process) |
| `headers`, `roots`, `metadata`, `state` | Request-local data |
| `callable.kind`, `.name`, `.auth`, `.route_id` | The component that was called |
| `session.id`, `.request_id` | Transport session and request identity |
| `session.workspace_path`, `.scope` | Workspace from roots; state scope |
| `session.state.enabled` | Whether state works |
| `await session.state.get(key)`, `.set(key, value)`, `.delete(key)` | JSON values; the endpoint must be async |
| `self.plugins.mcp.workspaces.list()`, `.current()`, `.get(path)` | Workspaces of this request |

The request contract and credential rules are on [Transport context and endpoint errors](../04-basics/05-transport-context-and-errors.md).

### Keep state between calls

Add this Stack to `stacks=[...]` and select both endpoints:

```python
class ProjectTools(Stack(BaseModel)):
    @POST("project")
    async def select_project(self, project: str) -> dict[str, str]:
        await self.plugins.mcp.session.state.set("project", project)
        return {"project": project}

    @GET("project")
    async def current_project(self) -> dict[str, str | None]:
        project = await self.plugins.mcp.session.state.get("project")
        return {"project": project}
```

```python
await client.call_tool("projecttools_select_project", {"project": "atlas"})
print((await client.call_tool("projecttools_current_project", {})).structured_content)
```

```text
{'project': 'atlas'}
```

The tool name is `projecttools_...`, not `project_tools_...`.

### Session state scope

One state bucket belongs to whatever ties a client's requests together:

| Protocol and transport | One bucket per | `session.scope` | State lasts |
| --- | --- | --- | --- |
| Handshake, any | MCP session | `session` | until the session ends |
| 2026-07-28, stdio or in-process | server process | `process` | until the process stops |
| 2026-07-28, HTTP with a credential | credential, then `mcp-session-id` if sent | `credential` | until the credential changes |
| 2026-07-28, HTTP, no credential, with `mcp-session-id` | header value | `header` | while the client sends it |
| 2026-07-28, HTTP, neither | nothing | `none` | one call |

The credential is the FastMCP auth principal with its subject, else a SHA-256 digest of `Authorization` and `X-API-Key`. In 2026-07-28, `session.id` names one request, not one client.

- Give each client its own token. A shared token shares state and result snapshots, unless clients send their own `mcp-session-id`.
- For paging, return a cursor and accept it as an argument. It works in every scope.
- With scope `none`, `state` calls raise `MCPSessionStateUnavailableError`. The client gets it as the tool error, and the server logs one warning.
- DevTools shows the scope of each transport on the server surface.
- Storage is process memory. Pass an `AsyncKeyValue` store as `session_state_store=` to keep it elsewhere.

### Use workspaces

`workspace_roots` names the directories that HTTP callers may select:

```python
api.fastmcp.server("support", workspace_roots=("/srv/workspaces",))
```

Entries must be absolute. A workspace from a caller outside them is ignored; with `()`, every HTTP workspace value is ignored. A path that is a tool argument is not checked by itself: call `self.plugins.mcp.workspaces.resolve(path)`, which returns the real path or raises `403 workspace_path_refused`. At most 64 workspace-scoped service activations run at a time; more get `429 endpoint_activation_limit`.

On the 2026-07-28 protocol the server cannot ask for roots during a call. It asks before the tool runs, and the client calls again:

```text
client ── call ───────────────▶ Stackemic    roots not known yet
client ◀─ roots/list request ── Stackemic    tool and middleware do not run
client ── call + roots ───────▶ Stackemic ──▶ middleware ──▶ tool
client ◀─ result ────────────── Stackemic ◀── middleware ◀── tool
```

| Call | Extra round trip |
| --- | --- |
| Managed tool, client with the roots capability | One per call |
| Native tool (`@server.tool` or a provider) | None |
| Client without the roots capability | None; a managed tool gets the fallback root |

Tools and middleware never see this round: `ctx.input_responses` stays `None` until the user answers a question of the tool, rate limits count one call, and caches match equal calls. A tool's own `InputRequiredResult` question also carries the roots request.

## Limits and failure behavior

| You see | Why | Do this |
| --- | --- | --- |
| No tools | No `api.fastmcp.server(...)` definition, wrong selectors, no adapter, or the app is not started | Check each of the four |
| `FastMCP server 'client' is already defined.` | Name used twice | Rename one |
| `FastMCP server definitions must be completed before serving starts.` | Server defined after startup | Define it at import time |
| `Unknown mcp endpoint selector 'User.nope' in surface 'client'.` | Wrong selector | Use `Owner.method` |
| `Unknown tool: 'project_tools_select_project'` | The owner is not split | Call `projecttools_select_project` |
| `401` on `/mcp/<name>` | No credential, or a refused one, on an `access="required"` server | Send credentials; see [access](#set-access-per-server) |
| `403: mcp_auth_context_missing` | Protected tool, no identity | Send credentials; do not weaken `access` |
| `MCP server 'admin' requires an application credential context before the installed proxy can start.` | Installed stdio of a protected server has no headers | [Give it credentials](#give-a-protected-server-credentials), or run `stackemic mcp setup APP` |
| `AttributeError: mcp` | `self.plugins.mcp` on an HTTP call | Test `"mcp" in self.plugins` |
| `401` | No token, or a refused one, on a protected server | Sign in; see [access](#set-access-per-server) |
| `421` or `413` | Foreign host, or body too large | See [streamable HTTP](#expose-streamable-http) |
| Startup notice `mcp_needs_one_process` | Several processes do not share sessions or snapshots | `http_app_options={"stateless_http": True}` and `tool_content={"decomposition": "never"}`, or one process |
| `429 endpoint_activation_limit` | More than 64 workspace activations | Retry later |
| `MCPSessionStateUnavailableError` | Scope `none` | Send `mcp-session-id` or a credential |

### Factory refresh

`await app.factories.refresh(Factory)` replaces that Factory's components on every server, and clients get `list_changed` notifications. A native component with the same name fails the refresh. See [Factories and Artefacts](../05-composition/05-factories.md).

## Related guides

- [Transport context and endpoint errors](../04-basics/05-transport-context-and-errors.md): request context and error mapping.
- [Use developer tools](../06-capabilities/13-developer-tools.md): the separate developer MCP server for coding agents (`stackemic-mcp`). Do not expose its tools as application tools.
