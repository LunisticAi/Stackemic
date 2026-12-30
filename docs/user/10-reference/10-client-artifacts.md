# Client artifact contracts

Look up the files, fields, options and errors of the client artifact and of the TypeScript
client here. For setup, Vite and `sync`, read [Serve and sync client artifacts](../06-capabilities/11-client-artifacts.md).

## One application, one typed call

```python title="app.py"
from stackemic import GET, POST, BaseModel, SchemaManagementConfig, Session, Stack, Stackemic
from stackemic.databases import SQLite
from stackemic.schema import Integer, Mapped, mapped_column

class User(Stack(BaseModel)):
    __tablename__ = "users"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    name: Mapped[str]

    @GET
    def list(self):
        return Session.query(User).all()

    @POST
    def create(self, name: str):
        user = User(name=name)
        Session.add(user)
        Session.flush()
        return user

api = Stackemic(
    "users-api", stacks=[User], database=SQLite("users.db"), prefix="/api", mode="dev",
    schema_management=SchemaManagementConfig(mode="bootstrap"), policy_defaults={"auth": False},
)
```

```js title="calls.mjs"
import { createStackemic } from "./src/stackemic/client.mjs";

const tenant = createStackemic({
  baseUrl: "http://127.0.0.1:8000/api",
  timeoutMs: 5_000,
  retry: { attempts: 3, methods: ["GET"] },
});

console.log((await tenant.UserStack.create({ name: "Ada" })).name);
console.log((await tenant.UserStack.list()).length, tenant.connection.state);

try {
  await tenant.UserStack.create({ name: 42 });
} catch (error) {
  console.log(error.name, error.status, error.code);
  console.log(error.fieldErrors[0]);
}
```

```bash
uvicorn app:api.app &
npx stackemic-client sync --out src/stackemic --emit-module esm > sync.log
node calls.mjs
```

```text
Ada
1 open
StackemicHttpError 422 request_validation_failed
{
  code: 'string_type',
  message: 'Input should be a valid string',
  field: 'name'
}
```

## Find the files

```text
 app.py, clients.py
        │ application start, stackemic sync, api.sync()
        ▼
 project cache  <cache root>/projects/<application name>/
        │
        ├── stackemic-client sync ──▶ your --out folder
        └── Vite plugin ────────────▶ import "stackemic"
```

The cache root is `STACKEMIC_CACHE_DIR`, else the user cache folder `stackemic`
(`~/.cache/stackemic` on Linux).



| Cache file | Content |
|---|---|
| `stackemic.artifacts.json` | The full artifact: every route |
| `clients/<name>.artifacts.json` | The artifact of one named client |
| `clients.json` | Index of the clients |
| `stackemic.models.json`, `models.json` | Model catalog |
| `router.json`, `openapi.json` | Route table and OpenAPI document |
| `meta.json` | Project key, project root, file list |
| `client.json`, `devtools_view.json`, `runtime_topology.json` | Export summary, DevTools data |



Each entry of `models` has the key `<module>:<class name>`. `App(child, prefix="Billing")` does not change that identity, only the public name:

```json
"billing.models:Invoice": { "module": "billing.models", "name": "Invoice", "public_name": "BillingInvoice" }
```

`public_name` is present only when a prefix changes the name. Client exports use it: `BillingInvoiceStack`.
`sync` checks the artifact first. If a client would refuse it, `sync` fails and writes nothing over the last artifact.

`api.sync()` returns `project_key`, `project_root`, `cache_dir`,
`artifacts` and `clients`. It raises `RuntimeError` when `STACKEMIC_RUNTIME_CACHE_DISABLE=1`.



| File in `--out` | Written |
|---|---|
| `stackemic.artifacts.json` | Always |
| `stackemic.d.ts`: types of the modules `stackemic` and `virtual:stackemic` | Always |
| `client.mjs`, `client.d.mts` | `--emit-module esm` |
| `client.cjs`, `client.d.cts` | `--emit-module cjs` |



You can commit these files: sync removes `generated_at` and `etag`, and writes each
`application.root` relative to `--out`, such as `"../.."`. A root on another Windows drive stays
absolute.

A sync into the source tree does not outdate the runtime. CLI flags, with `--check`, are in
[Serve and sync client artifacts](../06-capabilities/11-client-artifacts.md).

## Configure the client

Pass options to `createStackemic(options)`.



| Option | Default | Effect |
|---|---|---|
| `baseUrl` | `base_url` of the artifact | Server and prefix |
| `fetchImpl` | `globalThis.fetch` | Transport |
| `defaultHeaders` | none | Sent with each HTTP request |
| `timeoutMs` | none | Aborts one request |
| `retry.attempts` | `1` | Total tries, so no retry by default |
| `retry.methods` | `GET`, `PUT`, `DELETE` | Methods that can retry |
| `retry.statuses` | `429, 500, 502, 503, 504` | Statuses that retry, as network errors do |
| `retry.baseDelayMs`, `retry.maxDelayMs` | `100`, `1500` | Exponential delay, plus up to 25% |
| `startup` | `{ timeoutMs: 30000 }` | Wait while the runtime starts. `false` fails at once. |
| `idempotencyKeyFactory` | none | `({ id, spec, init })` gives the key of an idempotent endpoint |
| `interceptors` | none | `beforeRequest`, `afterResponse`, `onError` |
| `websocket` | `timeoutMs`: `10000` | Also `getToken`, `reconnect`, `createSocket(url, protocols)` |
| `allowInsecureHttp` | `false` | Without it, a browser refuses `http:` to a host other than localhost |
| `allowBodyOnGet` | `false` | Allow a body on `GET` |



`POST` and `PATCH` retry only if `retry.methods` lists them, on an idempotent endpoint, with a key
([Idempotency](../07-plugins/05-idempotency.md)). `startup` sends a request again only when it did
not run, or is safe to repeat. Preserved child clients (`apps`) get the same options.

Add to `calls.mjs`:

```js
const traced = createStackemic({
  baseUrl: "http://127.0.0.1:8000/api",
  interceptors: {
    beforeRequest: ({ init }) => ({ ...init, headers: { "x-trace": "t-1" } }),
    afterResponse: ({ id, response }) => console.log(id, response.status),
  },
});
traced.connection.onStateChange((state) => console.log("connection:", state));
await traced.UserStack.list();
console.log(traced.UserStack.create.url({ name: "Ada" }));
console.log(traced.client.endpoints.map((endpoint) => endpoint.id));
```

```text
connection: open
User_list 200
http://127.0.0.1:8000/api/users/create
[ 'User_create', 'User_list' ]
```

`beforeRequest` can return a new `init`. `afterResponse` runs only for a successful response.
`connection.state` is `connecting`, `open`, `reconnecting` or `failed`.

## Call a generated method



| Form | Meaning |
|---|---|
| `UserStack.create(input, options)` | Path and query names go to the URL, the other keys to the body |
| `UserStack.get(1)` | A bare value, for a method with one path parameter |
| `UserStack.create.url(input)` | The URL, with no request and no credentials |
| `client.request(id, { pathParams, query, body })` | Call by endpoint ID. Not for WebSocket. |
| `client.url(id, init)`, `client.resolve(id)` | URL or description of one endpoint |



`options` takes `headers`, `timeoutMs`, `signal` and other `fetch` fields, but not `body` or
`method`. The client sends `credentials: "omit"`, `redirect: "error"` and
`referrerPolicy: "no-referrer"` unless you set them.

A method exists for each endpoint that you write: `@POST("create_many")` with an `items`
parameter gives `create_many({ items: [...] })`. Only the names in the `required` list of the
request schema are required, so a parameter with a default is optional.

## Import from the generated module



| Export of `"stackemic"` | What it is |
|---|---|
| `createStackemic`, `stackemic` (also the default export) | Factory and default client |
| `client`, `apps` | Low-level client, preserved child applications |
| `UserStack`, one per stack | Methods, plus the model metadata, such as enums and routes |
| Plugin exports | From the client plugins |
| `stackemicArtifacts`, type `StackemicPeerClient` | Only with `peer_routes` |
| Types `StackemicGeneratedArtifacts`, `StackemicGeneratedEndpointMap`, `StackemicGeneratedBundle` | Types of the artifact and of the client |



A client object also has `stacks`, `models`, `schemas`, `connection` and `plugin`. A stack with
companions gives their methods too, under the namespace (`Stack.comments.list`). `stackemic` is
not an npm package: only the Vite plugin or `--emit-module` supplies it.

For method types, write `Parameters<typeof UserStack.create>[0]` and
`Awaited<ReturnType<typeof UserStack.create>>`. `@lunisticai/stackemic/browser` exports
`StackemicMethodInit<Artifacts, ExportName, Method>`, `StackemicMethodResult` (same arguments)
and `StackemicClientBundle`.

## Build with tsc or esbuild

Without Vite, emit a module. Use `cjs` for `module: "commonjs"`
(`node10` resolution works), and `esm` for `nodenext` or an ESM bundle.

```bash
npx stackemic-client sync --project users-api --out src/stackemic --emit-module cjs
```

```ts title="src/load.ts"
import { createStackemic } from './stackemic/client.cjs'

const api = createStackemic({ baseUrl: 'http://127.0.0.1:8000/api' })

export async function names() {
  const user = await api.UserStack.create({ name: 'Ada' })
  const wrong: number = user.name
  return wrong
}
```

```text
src/load.ts(7,9): error TS2322: Type 'string' is not assignable to type 'number'.
```

Keep the file extension in the import, so that TypeScript finds the declarations. The `cjs`
module uses `require()` on an ES module, which needs Node 22.12 or a bundler.

## Read a stream or a socket



| Call | Gives |
|---|---|
| `await TaskStack.watch(input)` on `@STREAM` | An async iterable of `{ data, event?, id?, retry? }` with `cancel()`, read once |
| `TaskStack.chat(input, { onMessage })` on `@WEBSOCKET` | A subscription, at once, with `state` and `dispose()` |



The socket takes its token from `websocket.getToken`, else from a bearer `Authorization` in
`defaultHeaders`. Any other default header makes the call throw. Examples and subscription
options: [Streaming and WebSockets](../06-capabilities/09-streaming-and-websockets.md).

## Catch errors



| Error class | When | Properties |
|---|---|---|
| `StackemicHttpError` | The server refuses | `status`, `code`, `serverMessage`, `details`, `fieldErrors`, `retryable`, `requestId`, `url`, `method`, `specId`, `bodyText` |
| `StackemicNetworkError` | No response | `causeError` |
| `StackemicAbortError` | Timeout or `signal` | |
| `StackemicStartupTimeoutError` | Not ready within `startup.timeoutMs` | `code`, `url`, `timeoutMs`, `causeError` |
| `StackemicStartupFailedError` | The runtime cannot start | As `StackemicHttpError` |
| `StackemicStreamError` | A stream sends `event: error` | `event` |
| `StackemicWebSocketError` | Passed to `onError` | `code` (`connection`, `protocol`, `message`, `callback`, `timeout`, `authentication`), `closeCode`, `pointer` |



`parseRateLimit(response)` reads the rate-limit headers as `limit`, `remaining`, `resetSeconds`
and `resetAt`.

## Load artifacts yourself

A page can also build its client at run time:

```js title="load.mjs"
import { createArtifactsStackemicClient } from "@lunisticai/stackemic/browser";

const api = await createArtifactsStackemicClient({
  endpoint: "http://127.0.0.1:8000/_stackemic/artifacts",
  clientOptions: { baseUrl: "http://127.0.0.1:8000/api" },
});
console.log((await api.UserStack.list()).map((user) => user.name));
```

```text
[ 'Ada' ]
```



| `@lunisticai/stackemic/browser` | Use |
|---|---|
| `createStackemicClient(artifacts, options)` | Client from an artifact object. `options` also takes `plugins`. |
| `loadStrictArtifactsV3(options)` | Fetch and validate |
| `createArtifactsStackemicClient(options)` | Both, plus `clientOptions` |
| `assertStrictArtifactV3(value)` | Validate only |



The fetch options are `endpoint` (default `/stackemic/artifacts`, so pass the runtime route
`/_stackemic/artifacts`), `query`, `fetchImpl`, `requestInit` and `expectedSha256`. The URL must
be `https:`, or `http:` to a loopback host.

`@lunisticai/stackemic/node` adds these:



| Function | Use |
|---|---|
| `sync(options)` | Returns `{ changed, drifted }` |
| `watchStackemicClient(options, onError)` | Sync on each change of `artifactsFile` or `artifactUrl`. Returns a watcher to `close()`. |
| `ensureGeneratedClient({ outputDir, artifactUrl, artifactsFile })` | Sync at Node startup. `STACKEMIC_DISABLE_AUTO_SYNC=1` skips it. |
| `generateClientModule`, `generateStackemicDeclarations` | The generated text, from an artifact |



The options of `sync` are `outDir` (required), `projectKey`, `client`, `artifactsFile`,
`artifactUrl`, `emitModule`, `check`, `plugins` and `expectedSha256` (SHA-256 of the fetched body).
The CLI has no flag for the digest.

## Read the artifact

The client accepts only `version: 3`.



| Top-level key | Content |
|---|---|
| `application` | `{ id, root }` of the root application |
| `applications` | Composed child applications only. `{}` when there is none. |
| `base_url` | Default `baseUrl` |
| `endpoints` | By endpoint ID, `<ClassName>_<method>` |
| `stacks` | By model ID, `<module>:<Class>`: `export_name`, `model_name`, `module`, `summary`, `description`, `methods`, `endpoint_ids`, `primary_model_id`, `model_ids`, `constellation_ids`, `surface_ids` |
| `exports` | Export name, such as `UserStack`, to stack ID |
| `models`, `schemas` | Model catalog, named JSON schemas |
| `client_surfaces` | Optional. Tool lists of client plugins. The frontend picks one and cannot add endpoints. |
| `peer_routes` | Optional, for a node network |
| `generated_at`, `etag` | Cache only |





| Endpoint keys | Content |
|---|---|
| `id`, `method`, `path` | `method` is an HTTP method or `WEBSOCKET` |
| `summary`, `description`, `tags` | Documentation text |
| `path_params`, `query_params`, `required_query_params` | Names; the `*_param_schemas` keys type them |
| `request_schema`, `request_required`, `request_example` | Input |
| `response_schema`, `success_status` | Output |
| `response_transport` | `json`, `text`, `sse`, `binary` or `websocket` |
| `stream_item_schema` | Only for `sse` |
| `error_contract`, `related_methods` | Declared errors by status, stack methods |
| `options` | `stream`, `is_async`, `cache_ttl`, `rate_limit`, `validation`, `permissions` |
| `options.autostart`, `.autostart_scope` | Services that the endpoint starts; `root`, `application`, `tenant`, `workspace` or `principal` |
| `options.idempotency` | `enabled: true`, `scope` (same values), optional `ttl_seconds` |



The client validates `autostart` but starts nothing. For a WebSocket endpoint, `response_schema`
describes each message, and `request_schema`, `stream_item_schema` and `success_status` are
`null`.

A model field `default` is the declared column default: a literal, the name of a callable (such
as `stackemic.core.models.base._utc_now`, never run), the SQL text of a server default, or
`null`. It does not change request schemas.

`etag` is a SHA-256 of the contract without `generated_at` and `etag`, also in child
applications. An unchanged application keeps its `etag`, and the same cache keeps
identical bytes.

## Compose applications

Each `applications` entry has `mode`, `mount_path`, `project_key` and `source_project_key`.

```text
 root artifact
 ├── stacks              "merge": the child adds its stacks here
 │                       with routes below /apps/<name>, or App(..., path=...)
 └── applications
     └── billing         "preserve", mounted at /apps/billing
         └── artifacts   apps.billing.InvoiceStack
```

A preserved child embeds its `artifacts`. Configure only the root project key: Stackemic syncs
the children first. Export names are in
[Generated JavaScript and TypeScript clients](../06-capabilities/10-generated-clients.md).

Two classes of one name, one in the root and one in a merged child, stay two stacks. If both
define a method of one name, generation fails with `Endpoint id '<id>' names two routes`. Rename
the class or the method.

## Read `peer_routes`

`Network(expose=...)` adds one entry per exposed route:

```json
{ "peer_routes": { "<route id>": { "kind": "call", "endpoint_id": "<endpoint id>" } } }
```

`kind` is `call`, `stream` or `websocket`. A `websocket` entry names a `WEBSOCKET` endpoint. The
others name the endpoint with the same method and path. The validator refuses an empty route ID,
other fields, an unknown kind and an unknown endpoint.

## Select a named client

`api.clients.client(name, endpoints=..., common=..., extend=...)` in `clients.py` declares it
([Serve and sync client artifacts](../06-capabilities/11-client-artifacts.md)). The cache index then reads:

```json
{"version": 1, "default": "users-api", "clients": {"browser": "clients/browser.artifacts.json", "users-api": "stackemic.artifacts.json"}}
```

`default` is the application name. A client with that name replaces the full artifact as the
default.

A client artifact keeps, for the selected endpoints:



| Part | What stays |
|---|---|
| `endpoints`, `peer_routes` | The selected ones |
| `related_methods` | Entries of kept stacks |
| `stacks`, `exports` | Stacks with a kept method, in order |
| `models` | Models that a kept stack or method names, copied whole |
| `schemas` | The ones that kept endpoints and models reference |
| `client_surfaces` | Narrowed by the plugin that owns it |
| `version`, `application`, `applications`, `base_url` | Unchanged |



A client file is rewritten only when its content changes.

## Fix artifact errors

`stackemic-client` prints `[stackemic-client] <message>` and exits 1. Errors of named clients
and of `clients.py` are in [Serve and sync client artifacts](../06-capabilities/11-client-artifacts.md).



| You see | Why | Do this |
|---|---|---|
| `Unsupported artifact version: 2` | Another format | Generate it again |
| `Missing applications`, `Invalid applications: expected object` | No object under `applications` | Generate it again. Do not edit it. |
| `Invalid Stackemic artifacts for projectKey "<key>", client "<name>" at "<path>" (cache root "<root>", sha256 "<digest>"): ...` | The cached file is invalid | Compare the digest between two commands, and share one `STACKEMIC_CACHE_DIR` |
| `artifact SHA-256 digest does not match the expected digest` | `expectedSha256` differs | Check the source |
| `artifact URL must use https: or a loopback http: host` | Plain HTTP to a remote host | Use HTTPS or a file |
| `Unable to read strict artifact file: <path>` | No JSON file there | Fix the path |
| `Insecure HTTP baseUrl is forbidden in browser mode (use HTTPS)` | `http:` to a remote host | Use HTTPS |



## Next step

- [Generated JavaScript and TypeScript clients](../06-capabilities/10-generated-clients.md): results, exports, light members.
- [Endpoint projections](13-endpoint-projections.md): selectors for named clients.
