# JavaScript and TypeScript client

Call your Python endpoints as typed JavaScript methods. The backend supplies
the names, inputs, and return types. Plain JavaScript works too.

```python title="app.py"
from __future__ import annotations

from stackemic import POST, BaseModel, Session, Stack, Stackemic
from stackemic.databases import SQLite

class Task(Stack(BaseModel)):
    __tablename__ = "tasks"

    title: str
    done: bool = False

    def post(self, title) -> Task:
        task = Task(title=title)
        Session.add(task)
        Session.flush()
        return task

    def get(self, done: bool | None = None) -> list[Task]:
        query = Session.query(Task)
        if done is not None:
            query = query.filter(Task.done == done)
        return query.all()

    @POST
    def complete(self, id) -> Task:
        task = Session.get(Task, id)
        task.done = True
        return task

api = Stackemic(
    "tracker",
    stacks=[Task],
    database=SQLite("tracker.db"),
    prefix="/api",
    mode="dev",
    schema_management={"mode": "bootstrap"},
    policy_defaults={"auth": {"enabled": False, "required": False}},  # public, for this demo
)
app = api.app
```

Start it with `uv run stackemic run app:app`. In a frontend that has the
`stackemic` Vite plugin, call it:

```ts
import { TaskStack } from "stackemic";

const task = await TaskStack.post({ title: "Book dentist" });
const openTasks = await TaskStack.get({ done: false });
console.log(openTasks.map((row) => row.title));
console.log((await TaskStack.complete({ id: task.id! })).done); // id has a default
```

```text
[ 'Book dentist' ]
true
```

`Task` gives the export `TaskStack`, with only the methods you declare. A method
takes one flat object and runs on the backend, with its checks and transaction.

## Get the `stackemic` module

`stackemic` is not an npm package. It is generated from the running backend.
With Vite, the import
`virtual:stackemic` works too.

```text
app.py running ──▶ client artifact ─┬─▶ Vite plugin ──▶ module "stackemic"
                                    └─▶ stackemic-client sync ──▶ files
```



| Where the code runs | Import from | Made by |
| --- | --- | --- |
| Vite with the `stackemic` plugin | `"stackemic"` | The plugin, in memory |
| Build without Vite, or Node.js | `"./stackemic-client/client.mjs"` | `stackemic-client sync --emit-module esm` |



In Node.js, pass `baseUrl` to `createStackemic`. Jest and other tools without the plugin cannot resolve `"stackemic"`. With the
backend on port 8000, write the files:

```bash
npx stackemic-client sync --emit-module esm
```

It writes `client.mjs`, the declarations, and the contract into
`./stackemic-client/`. After a backend change, Vite reloads the page. Run `sync`
again for the files and types, then recompile. Setup is in [Build the tracker frontend](../02-tutorial/02-frontend.md), other sources and flags
in [Serve and sync client artifacts](../06-capabilities/11-client-artifacts.md).

## Reuse the generated types

Extract types from the methods instead of copying backend fields:

```ts
import { TaskStack } from "stackemic";

type NewTask = Parameters<typeof TaskStack.post>[0];
type TaskRow = Awaited<ReturnType<typeof TaskStack.get>>[number];

const input: NewTask = { title: "Book dentist" };
const rows: TaskRow[] = await TaskStack.get();
```



| The endpoint declares | The method returns |
| --- | --- |
| A model or a list | The object, or an array of typed rows |
| Text, or binary | `string`, or `ArrayBuffer` |
| Status 204 | `undefined` |
| `@STREAM` | An async event stream |
| WebSocket | A subscription at once, with `state` and `dispose()` |



See [Streaming and WebSockets](../06-capabilities/09-streaming-and-websockets.md).

## Pass request options

The second argument holds request options, so a field named `body` or `signal`
stays a field. It takes `headers`, `timeoutMs`, and each `fetch` option except
`body` and `method`.

```ts
import { TaskStack } from "stackemic";

const controller = new AbortController();
const tasks = await TaskStack.get(
  { done: false },
  { signal: controller.signal, timeoutMs: 5_000 },
);
const address = TaskStack.get.url({ done: false }); // no request is sent
```

`address` is `/api/tasks?done=false`. Each method has `.url(input)`.

## Handle a failed call

```ts
import { StackemicHttpError } from "@lunisticai/stackemic/browser";
import { TaskStack } from "stackemic";

try {
  // @ts-expect-error: a wrong type, to show the check of the backend
  await TaskStack.post({ title: 7 });
} catch (error) {
  if (error instanceof StackemicHttpError) {
    console.log(error.status, error.code, error.fieldErrors);
  }
}
```

It prints:

```text
422 request_validation_failed [
  {
    code: 'string_type',
    message: 'Input should be a valid string',
    field: 'title'
  }
]
```



| Error thrown | Meaning |
| --- | --- |
| `StackemicHttpError` | The backend answered an error: `status`, `code`, `serverMessage`, `fieldErrors`, `retryable`, `details`, `requestId` |
| `StackemicStartupTimeoutError` | No ready backend when the startup wait ended |
| `StackemicStartupFailedError` | 503 `runtime_startup_failed`: read the backend log |
| `StackemicAbortError` | The `signal` or `timeoutMs` stopped the request |
| `StackemicNetworkError` | The request got no answer |
| `StackemicStreamError` | An event stream sent an error event |



A call made before the backend is ready waits up to 30 seconds. It is sent
again only when that cannot run it twice. The rules and
`stackemic.connection.state` are in
[Configure client requests and deployment](../03-guides/05-client-requests.md).

## Configure a whole client

`createStackemic` returns a client with its own settings:

```ts
import { createStackemic } from "stackemic";
import { parseRateLimit } from "@lunisticai/stackemic/browser";

export const api = createStackemic({
  defaultHeaders: { "X-App": "tracker" },
  timeoutMs: 5_000,
  interceptors: {
    afterResponse: ({ response }) => {
      console.log(parseRateLimit(response).remaining);
    },
  },
});
// api.TaskStack.get()
```



| Option | Default | Effect |
| --- | --- | --- |
| `baseUrl` | Same origin | Address of the API; a browser refuses plain `http:` except on localhost |
| `allowInsecureHttp` | `false` | Allows that plain `http:` address |
| `defaultHeaders`, `timeoutMs` | None | Sent with, or applied to, each request |
| `fetchImpl` | `globalThis.fetch` | Function that sends the requests |
| `retry` | 1 attempt | `attempts`, `statuses` (429, 500, 502, 503, 504), `methods` (GET, PUT, DELETE; POST and PATCH also need an idempotency key), `baseDelayMs` 100, `maxDelayMs` 1500 |
| `startup` | `{ timeoutMs: 30000 }` | Wait for the backend; `false` fails at once |
| `idempotencyKeyFactory` | None | Makes the `Idempotency-Key` of an idempotent endpoint |
| `interceptors` | None | `beforeRequest`, `afterResponse`, `onError` |
| `allowBodyOnGet` | `false` | Allows a body in a `GET` |
| `websocket` | None | WebSocket settings, such as `getToken` |
| `plugins` | None | Client plugins |



`parseRateLimit(response)` reads the `X-RateLimit-*` headers as `limit`,
`remaining`, `resetSeconds`, and `resetAt`.

## Find a member of the client

The client of `createStackemic`, and the `stackemic` export, hold:



| Member | Content |
| --- | --- |
| `TaskStack` and each other export | Typed methods |
| `stacks`, `models`, `schemas` | Stacks and models by model id, and the JSON schemas |
| `apps` | Clients of preserved child applications |
| `connection` | `state` and `onStateChange(listener)` |
| `plugin` | Values of the client plugins |
| `client` | Low level: `request`, `url`, `resolve`, `endpoints`, `connection` |



```ts
import { stackemic } from "stackemic";

const done = await stackemic.client.request("Task_get", { query: { done: true } });
const path = stackemic.client.resolve("Task_get").path; // "/api/tasks"
```

`client.request` takes an endpoint id, then `pathParams`, `query`, and `body`.

## Know the export names

Each Stack in `stacks=[...]` gives one `<Name>Stack` export, where `<Name>` is
the class name, or the model name for `Stack(Model)`. A composed model with its
own endpoints keeps an export too:

```python
stacks=[Stack(Project, Revision, Comment)]  # only Comment has endpoints
```

```js
import { CommentStack, ProjectsStack } from "stackemic";

CommentStack.recent.url();           // "/api/comments/recent"
ProjectsStack.comment.recent.url();  // "/api/comments/recent"
```

`Project` and `Revision` get no export. Two Stacks on one model give two
exports, and equal names get a module prefix.

In a composed application, use the `projectKey` of the root. Merged stacks stay
top-level exports, and preserved child applications are under `apps`:

```js
import { apps } from "stackemic";

apps.billing.InvoiceStack; // child "billing"
```

A named client of `clients.py` gives a smaller module, see
[Serve and sync client artifacts](../06-capabilities/11-client-artifacts.md). `@lunisticai/stackemic-tanstack`
adds query-cache helpers, and `@lunisticai/stackemic-webmcp` serves browser agents.

Next: [Build the tracker frontend](../02-tutorial/02-frontend.md), or
[Use the client with React Query](../03-guides/03-react-query.md).
