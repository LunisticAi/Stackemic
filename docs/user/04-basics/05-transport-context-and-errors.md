# Transport context and endpoint errors

Raise an error once and every caller gets it: HTTP, MCP, CLI and in-process
code. An endpoint can also read who calls it and, over MCP, talk to the user.

```python title="app.py"
import asyncio

from fastmcp import Client
from stackemic import POST, BaseModel, Stack, Stackemic
from stackemic.adapters.fastmcp import FastMCPAdapter
from stackemic.adapters.starlette import StarletteAdapter
from stackemic.databases import SQLite
from stackemic.errors import ErrorDetail, ValidationError
from stackemic.tooling.testing.helpers import LifespanTestClient

class Workspace(Stack(BaseModel)):
    @POST(auth=False)
    def rename(self, name: str) -> dict:
        if not name.strip():
            raise ValidationError(
                "Workspace name cannot be empty",
                errors=[ErrorDetail("blank_name", "Enter a name", field_name="name")],
            )
        return {"name": name}

api = Stackemic(
    "workspace-api",
    stacks=[Workspace],
    database=SQLite(":memory:"),
    adapters=[StarletteAdapter(), FastMCPAdapter()],
)
mcp = api.fastmcp.server("workspace", endpoints={"Workspace.rename": {}})

async def call_tool(name: str, arguments: dict) -> None:
    async with Client(mcp) as client:
        result = await client.call_tool(name, arguments, raise_on_error=False)
        print(result.content[0].text)

with LifespanTestClient(api.app) as client:
    response = client.post("/workspace/rename", json={"name": " "})
    print(response.status_code, response.json()["detail"])
    asyncio.run(call_tool("workspace_rename", {"name": " "}))
```

`python app.py` prints the HTTP response (wrapped here), then the MCP result:

```text
422 {'code': 'validation_failed', 'message': 'Workspace name cannot be empty',
     'http_method': 'POST', 'route': '/workspace/rename', 'method': 'rename',
     'details': {'errors': [{'code': 'blank_name', 'message': 'Enter a name',
                             'field': 'name'}]}}
rename failed with status 422: validation_failed: Workspace name cannot be empty
```

## Raise an expected error

Import these from `stackemic.errors` and raise them in your method. No handler
or registration is necessary.



| Class | Status | `detail.code` |
| --- | ---: | --- |
| `ValidationError` (takes `errors=[ErrorDetail(...)]`) | 422 | `validation_failed` |
| `PermissionDeniedError` | 403 | `permission_denied` |
| `NotFoundError` | 404 | `not_found` |
| `ConflictError` | 409 | `conflict` |
| `RateLimitError` (takes `retry_after=`) | 429 | `rate_limited` |
| `RequestTimeoutError` | 503 | `request_timeout` |
| `ExecutionCancelledError` | 503 | `execution_cancelled` |
| `ConcurrencyLimitError` | 503 | `concurrency_limit_exceeded` |
| `DatabaseBusyError` | 503 | `database_busy` |
| `DatabasePoolExhaustedError` | 503 | `database_pool_exhausted` |
| `StackemicError` (base; pass `status=`, `code=`) | Yours | Yours |



Send only text that is safe for clients. Errors of status 500 or more are
redacted when `debug_errors=False`, unless their class permits exposure. A
stream that fails after its first item ends with the same error; see
[Error Mapping](../10-reference/08-error-mapping.md).

## Map the errors of other code

For exception classes that you do not raise as `StackemicError`, give
`Stackemic` two options. `error_mappings` sets a status for a trusted class that
has a `code`. `error_mapper` decides for the other exceptions.

```python title="app.py (add)"
from stackemic import GET, PATCH
from stackemic.errors import StackemicError

class ConfigurationError(Exception):
    code = "configuration_error"

class RevisionConflict(Exception):  # from a library: no public code
    pass

def map_error(exc, route):
    if isinstance(exc, RevisionConflict) and route.http_method == "PATCH":
        return StackemicError("Workspace changed", status=409, code="workspace_conflict")
    return None  # answers a redacted 500
```

```python title="app.py (add to Workspace)"
    @GET(auth=False)
    def load(self) -> dict:
        raise ConfigurationError("No region is configured")

    @PATCH(auth=False)
    def move(self) -> dict:
        raise RevisionConflict()
```

```python title="app.py (add to Stackemic)"
api = Stackemic(  # keep the other arguments
    ...,
    error_mappings={ConfigurationError: {"status": 400}},
    error_mapper=map_error,
)
```



| Call | Status | `detail.code` and `detail.message` |
| --- | ---: | --- |
| `GET /workspace/load` | 400 | `configuration_error`, "No region is configured" |
| `PATCH /workspace/move` | 409 | `workspace_conflict`, "Workspace changed" |
| Any unmapped exception | 500 | `internal_error`, "Internal server error" |



This is the order for each exception:

```text
StackemicError ──────── yes ──▶ response
      │ no
in error_mappings ───── yes ──▶ response with that status
      │ no
error_mapper ── StackemicError ─▶ response
      │ None
redacted 500
```

Both work on every transport. Do not catch and translate in each endpoint.

## Read who calls

Add the method, and publish it as a tool in place of the `mcp =` line:

```python
mcp = api.fastmcp.server("workspace", endpoints={"Workspace.rename": {}, "Workspace.whoami": {}})
```

```python title="app.py (add to Workspace)"
    @GET(auth=False)
    def whoami(self) -> dict:
        return {
            "mcp": "mcp" in self.plugins,  # self.plugins.mcp exists on MCP calls only
            "client": self.request.client,
            "authorized": bool(self.request.headers.get("authorization")),
        }
```

`GET /workspace/whoami` answers this over HTTP:

```text
{'mcp': False, 'client': ['testclient', 50000], 'authorized': False}
```

The `workspace_whoami` tool answers this to an in-process MCP client:

```text
mcp: true
client: null
authorized: false
```



| Read | Gives | Over HTTP |
| --- | --- | --- |
| `self.request.headers`, `.url`, `.client`, `.state` | Live request data | Works |
| `self.plugins.mcp` | MCP facts, such as `client_name`, `transport`, `session` and `roots` | Absent: test `"mcp" in self.plugins` first |



All its fields are in [FastMCP](../08-adapters/03-fastmcp.md). The functions
of `fastmcp.server.dependencies` also work in a `def` or `async def` endpoint:



| Function | Returns |
| --- | --- |
| `get_context()` | The FastMCP `Context` of this call |
| `get_http_request()` | The HTTP request, on an HTTP transport |
| `get_access_token()` | The token of the signed-in caller, or `None` |



A `def` method runs in a worker thread with a copy of the context variables of
its caller. A variable that it sets stays in that call.

## Send messages and ask the user

An `async def` endpoint can send log messages and progress, and ask questions,
on every MCP transport. Add `"Workspace.build": {}` to `endpoints=`:

```python title="app.py (add to Workspace)"
    @GET(auth=False)
    async def build(self) -> dict:
        from fastmcp.server.dependencies import get_context

        context = get_context()
        await context.info("Reading the sources")
        await context.report_progress(1, 2)
        answer = await context.elicit("Which city?", str)
        return {"city": answer.data if answer.action == "accept" else "all"}
```

In `app.py`, a test client answers `Paris`:

```python
async def reply(message, response_type, params, context):
    return {"value": "Paris"}

async def ask_city() -> None:
    async with Client(mcp, mode="legacy", elicitation_handler=reply) as client:
        result = await client.call_tool("workspace_build", {})
        print(result.content[0].text)  # city: Paris

with LifespanTestClient(api.app):
    asyncio.run(ask_city())
```

`elicit()` needs an MCP protocol before 2026-07-28, so the example sets
`mode="legacy"`. FastMCP also deprecates `context.info` in 2026-07-28.

## Require a signed-in caller on MCP

Set `access` on the server:



| `access=` | Effect |
| --- | --- |
| `"inherit"` (default) | Each route keeps its own authentication rule |
| `"required"` | Every caller needs authentication. Over HTTP, others get `401`, also for the list of tools |
| `"public"` | No authentication |



```python
api.fastmcp.server("workspace", endpoints={"Workspace.rename": {}}, access="required")
```

In a test that calls a registered tool function directly, you can pass
`_request_context`, an object with a `headers` attribute. A mapping is refused,
so a tool argument cannot supply it.

## Know what stays private

Credentials stay in their request. They are not stored in adapter settings,
runtime metadata, generated files or global state.



| In a response | Shown as |
| --- | --- |
| The value of any other request header, such as `Authorization` or an API key | `[REDACTED]` |
| Runtime token and artifact identity | `[REDACTED]` |
| Transport and routing headers, such as `Host` or `User-Agent` | Unchanged |
| `x-stackemic-default-workspace-path`, `x-stackemic-workspace-path`, `x-mcp-workspace-path` and one client-specific alias | Unchanged, unless the value is a scheme and credential such as `Bearer ...` |



An installed stdio relay keeps caller-supplied application credentials apart
from its private runtime-control token. It resolves a new runtime target only
when the runtime refuses the current one. Reconnection fails closed if the
server disappears or its authentication contract changes: see
[Security](../09-operate/02-security.md).

## Fix a failure



| You see | Why | Do this |
| --- | --- | --- |
| 500 `internal_error` over HTTP from code that reads `self.plugins.mcp` | It exists only on MCP calls | Test `"mcp" in self.plugins` first |
| 500 `internal_error` over HTTP from `build` | `get_context()` needs an MCP call | Publish it as a tool only, or test `"mcp" in self.plugins` |
| Tool error 403 `mcp_auth_context_missing` | `access="required"` and the call has no headers | Call over HTTP with credentials |
| Tool error `internal_error`; the log says `elicitation via server-initiated requests is unavailable on 2026-07-28 connections.` | The client uses that protocol | Use a client with an older protocol |
| 500 `error_mapping_failed` | A mapped exception has no valid `code` or `details` | Give it a string `code` |
| 500 `error_mapper_failed` | The mapper failed or returned a wrong value | Return a `StackemicError` or `None` |



## Related guides

- [Error Mapping](../10-reference/08-error-mapping.md): the error body, client errors and mapping rules.
- [Group tasks into projects](../02-tutorial/05-project-task-hybrid.md): refuse bad input in a full application.
