# Serve and sync client artifacts

The client artifact is a JSON description of your endpoints and types. The frontend builds
its typed methods from it. Use this page to get the artifacts into a frontend and to choose which
endpoints it sees.

## From Python to a TypeScript call

```python title="app.py"
from stackemic import DELETE, GET, POST, BaseModel, SchemaManagementConfig, Session, Stack, Stackemic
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

    @DELETE("{id}")
    def delete(self, id: int) -> None:
        Session.delete(Session.get(User, id))

api = Stackemic(
    "users-api", stacks=[User], database=SQLite("users.db"), prefix="/api", mode="dev",
    schema_management=SchemaManagementConfig(mode="bootstrap"), policy_defaults={"auth": False},
)
```

```js title="calls.mjs"
import { createStackemic } from "./src/stackemic/client.mjs";

const { UserStack } = createStackemic({ baseUrl: "http://127.0.0.1:8000/api" });

await UserStack.create({ name: "Ada" });
console.log((await UserStack.list()).map((user) => user.name));
```

```bash
npm add @lunisticai/stackemic
uvicorn app:api.app &
npx stackemic-client sync --out src/stackemic --emit-module esm
node calls.mjs
```

```text
[stackemic-client] client artifacts written in src/stackemic: stackemic.artifacts.json, stackemic.d.ts, client.mjs, client.d.mts
[ 'Ada' ]
```

The files get from Python to your frontend in one of these ways:

```text
 app.py, clients.py
        │ application start, or stackemic sync
        ▼
 project cache ──▶ Vite plugin ──────────▶ import "stackemic"
        │
        └──▶ stackemic-client sync ──▶ files in your source tree
                      ▲
 GET /_stackemic/artifacts (a running backend)
```

The package needs the Node.js and npm versions in
[Generated JavaScript and TypeScript clients](10-generated-clients.md).

## Use the client in Vite

The Vite plugin reads the project cache and serves the client as the module `stackemic`. You
commit no generated file.

```ts title="vite.config.ts"
import { defineConfig } from "vite";
import { stackemic } from "@lunisticai/stackemic/vite";

export default defineConfig({
  plugins: [stackemic({ projectKey: "users-api" })],
});
```

```ts title="main.ts"
import { UserStack } from "stackemic";

const users = await UserStack.list();
console.log(users.map((user) => user.name)); // [ 'Ada' ]
```

`projectKey` is the application name. During `vite serve`, the plugin:

- waits until the backend has written the artifacts;
- forwards the route prefixes of the application, such as `/api`, to the running backend
  (your own `server.proxy` entry for a path wins);
- reloads the page when the artifacts change.

The forwarding finds a backend of your user that runs with `mode="dev"`. The artifacts must be
in the same cache (`STACKEMIC_CACHE_DIR`). A build or a deployed frontend does not forward.

### Start the backend with the dev server

```ts
stackemic({ projectKey: "users-api", startRuntime: true })
```

The plugin runs `stackemic launch users-api asgi` on a free loopback port, so the application
must be installed for your OS user. It forwards to that runtime only.



| The plugin needs | It takes |
|---|---|
| Stackemic CLI | `.venv` of the backend project root that the cache records, then of the Vite root and its parents, else `stackemic` on `PATH` |
| Runtime profile | `STACKEMIC_RUNTIME_PROFILE`, else the development profile of the backend checkout ([Production](../09-operate/03-production.md)) |



A dev server restart keeps the launcher. Closing the dev server stops the launcher, not the
application runtime: run `stackemic runtime stop users-api`. If another installation already runs
the shared runtime, the launcher hands off to it
([Troubleshooting](../09-operate/08-troubleshooting.md)). `vite build` starts nothing.

### Plugin options



| Option | Default | Effect |
|---|---|---|
| `projectKey` | required | The application to read |
| `client` | the default client | A named client of `clients.py`. `vite serve` waits for a name that is not defined yet. |
| `startRuntime` | `false` | Start the application runtime with `vite serve`. A value that is not a boolean is an error. |
| `startupMaxWaitMs` | no limit for `vite serve`, `15000` for a build | How long to wait for the artifacts |
| `retryDelayMs` | `250` | Time between two reads while it waits |
| `verbose` | on, unless `NODE_ENV=production` | Log the progress |
| `plugins` | `[]` | Client plugins |



## Give a frontend only some endpoints

The default client holds every endpoint. Declare a named client in `clients.py`, beside `app.py`:

```python title="clients.py"
from app import api

api.clients.client(
    "browser",
    endpoints=["User.*", {"User.list": {"name": "all"}}],
    extend={"User.delete": {"enabled": False}},
)
```

```js title="calls.mjs: replace the last line"
console.log((await UserStack.all()).map((user) => user.name)); // GET of User.list
console.log("delete" in UserStack);
```

Restart the backend, so that it loads `clients.py`. Then sync and run:

```bash
npx stackemic-client sync --client browser --out src/stackemic --emit-module esm
node calls.mjs
```

```text
[ 'Ada', 'Ada' ]
false
```

In Vite, set `stackemic({ projectKey: "users-api", client: "browser" })`.



| Argument of `api.clients.client` | Effect |
|---|---|
| `name` | Letters, digits, `.`, `_`, `-`. One definition per name. Without it you define the default client, so `api.clients.client(endpoints=["User.list"])` narrows what every frontend gets. |
| `endpoints` | Selectors such as `"User.*"`, or dictionaries of overrides |
| `common` | Overrides that CLI and MCP surfaces can share |
| `extend` | Overrides for this client only |





| Override | Effect |
|---|---|
| `name` | Rename the method. `.` and `-` become `_`. |
| `enabled=False` | Leave the endpoint out |
| `summary`, `description`, `tags` | Change the documentation text |
| `access`, `arguments` | For CLI and MCP. Ignored in `endpoints` and `common`, refused in `extend`. |



Define clients before the application serves. A named client limits the methods of the client,
not what the server accepts: protect endpoints with permissions. The selector rules are in
[Endpoint projections](../10-reference/13-endpoint-projections.md), and the files of each client in
[Client Artifact Contracts](../10-reference/10-client-artifacts.md).

## Sync generated files

```bash
# from a running backend (default http://127.0.0.1:8000/_stackemic/artifacts)
npx stackemic-client sync --out src/stackemic
# from the local project cache, without a running backend
npx stackemic-client sync --project users-api --out src/stackemic
# from a copied file
npx stackemic-client sync --artifacts-file ./stackemic.artifacts.json --out src/stackemic
# in CI: the flags of your sync plus --check writes nothing and fails on a difference
npx stackemic-client sync --project users-api --out src/stackemic --emit-module esm --check
```

With `browser` files in `src/stackemic`, a check against the default client fails:

```text
[stackemic-client] generated client is out of date: stackemic.artifacts.json, stackemic.d.ts, client.mjs, client.d.mts
```

`sync` writes `stackemic.artifacts.json` and the declarations `stackemic.d.ts`. Add
`--emit-module` for a runtime module: a run without it removes the module files. You can commit the files.



| Command | Effect |
|---|---|
| `sync` | Write the files once (default command) |
| `dev` | Watch: poll the URL every 2 s, or watch `--artifacts-file` |
| `eject` | The same files as `sync`, with another message |





| Flag | Default | Effect |
|---|---|---|
| `--out <dir>` | `./stackemic-client` | Output directory |
| `--project <key>` | none | Read the local cache. Use it with `sync`, not with watch mode. |
| `--artifacts-file <path>` | none | Read a file. `--project` wins over it, and it wins over the URL. |
| `--artifact-url <url>` | `http://127.0.0.1:8000/_stackemic/artifacts` | `https:`, or `http:` to a loopback host |
| `--client <name>` | default client | Not with `--artifacts-file` alone |
| `--emit-module esm\|cjs` | none | Also write `client.mjs` or `client.cjs`, with declarations |
| `--watch` | off | The same as `dev` |
| `--check` | off | Exit 1 on a difference. Only with `sync`. |
| `--help`, `--version` | | Print and exit |



The exact file contract, `tsc` builds without Vite, and the Node sync API are in
[Client Artifact Contracts](../10-reference/10-client-artifacts.md).

## Write the artifacts without a server

A frontend build machine has no running backend. `stackemic sync` loads the application and
writes the artifacts to the project cache:

```bash
stackemic sync app:api
```

```text
synced users-api -> .../projects/users-api/stackemic.artifacts.json
```

In Python, `from stackemic import sync` and call `sync(api)`. On a failure the command prints
`Error: ...` and exits 1. Its options, all unset by default, are `--mode`, `--project-root`,
`--workspace-path`, `--database-path`, `--cache-dir`, `--service-home`, and `--runtime-origin`.

The export reads `clients.py` and `webmcp.py` beside the exported `app.py`; an installed
application uses its declared adapter export. A second application object with the same name does
not inherit them, and `stackemic-client` cannot create them.

## Fetch the artifacts over HTTP

```bash
curl 'http://127.0.0.1:8000/_stackemic/artifacts?client=browser'
```

The route exists when the DevTools runtime tools are on. `mode="dev"` or `STACKEMIC_MODE=dev`
turns them on, by default for loopback clients only. The default mode is production.

## Fix errors



| You see | Why | Do this |
|---|---|---|
| `Stackemic client "nope" is not defined for projectKey "users-api". Defined clients: browser, users-api.` | `--client` or Vite `client` names no client | Use a listed name, or declare it |
| `vite serve` repeats `No cached artifacts for projectKey users-api yet` | No artifacts, or `client` names no client | Start the backend, or fix the name |
| `Unable to fetch strict artifact: 404` with `--client` | The route answers `client_not_defined` | The same |
| `Stackemic artifacts for project "users-api" were not found in the local cache.` | No artifacts in this cache | Start the backend, or run `stackemic sync`; share `STACKEMIC_CACHE_DIR` |
| `--client needs --project or --artifact-url` | A file holds one client | Pick a source |
| HTTP 403 on the artifacts route | The caller is not loopback | Sync on the backend host, or copy the file |
| HTTP 503 `runtime_not_ready` from Vite | No backend runs, or it is still starting | Start it. With `startRuntime`, read the launcher error and restart the dev server. |
| `ValueError`: `Client 'browser' gives method ... to two endpoints` | Two overrides give one method name | Rename one |
| `TypeError`: `'access' does not apply to a generated client` | `access` or `arguments` in `extend` | Move it to `endpoints` or `common` |
| `Client definition <path> contains no registered clients.` | `clients.py` declares none | Call `api.clients.client` |



## Next step

- [Build the tracker frontend](../02-tutorial/02-frontend.md) builds a complete Vite interface.
- [Client Artifact Contracts](../10-reference/10-client-artifacts.md) specifies every artifact field and file error.
- [WebMCP](../08-adapters/06-webmcp.md) publishes endpoints as WebMCP tools.
