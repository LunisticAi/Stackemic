# Configure client requests and deployment

Set tokens, timeouts and retries on the generated TypeScript client, handle its errors, and point it at a deployed API. Examples use the chapter 1 `TaskStack` of [Build the tracker frontend](../02-tutorial/02-frontend.md).

## Create a configured client

`createStackemic` returns the same typed Stacks with your settings:

```ts title="src/client.ts"
import { createStackemic } from "stackemic";

export const api = createStackemic({
  timeoutMs: 5_000,
  retry: { attempts: 3 },
  interceptors: {
    afterResponse: ({ id, response }) => { console.log(String(id), response.status); },
  },
});

const task = await api.TaskStack.post({ title: "Book dentist" });
await api.TaskStack.complete({ id: task.id });
```

```text
Task_post 201
Task_complete 201
```

For a signed-in user, pass `defaultHeaders: { Authorization: "Bearer <token>" }`, and create a new client when the token changes. Your application or your identity provider supplies the token ([Auth](../07-plugins/02-auth.md)), and the backend still decides what the caller may do. Never put secrets in source code, artifacts or project keys.

## Handle a failed request

Make the backend refuse to complete a task twice. In `app.py`, import `ConflictError` from `stackemic.errors` and change `complete`:

```python
    @POST
    def complete(self, id) -> Task:
        """Mark one task as complete."""
        row = Session.get(Task, id)
        if row.done:
            raise ConflictError("Task is already complete.", details={"task_id": row.id})
        row.done = True
        Session.commit()
        return row
```

`complete` on a completed task, such as task 1 of chapter 1, then throws `StackemicHttpError`:

```ts
import { StackemicHttpError } from "@lunisticai/stackemic/browser";
import { TaskStack } from "stackemic";

try {
  await TaskStack.complete({ id: 1 });
} catch (error) {
  if (!(error instanceof StackemicHttpError)) throw error;
  console.log(error.message);
  console.log(error.status, error.code, error.details, error.retryable);
}
```

```text
Stackemic request failed (POST /api/tasks/complete) 409: Task is already complete.
409 conflict { task_id: 1 } false
```



| Field of `StackemicHttpError` | Value |
| --- | --- |
| `status`, `requestId` | HTTP status and the `X-Request-ID` of the answer |
| `code`, `serverMessage` | `detail.code` and `detail.message` of the body |
| `details` | The `detail.details` object, frozen; `{}` when absent |
| `fieldErrors` | `details.errors`: `code`, `message` and `field` of each invalid input |
| `retryable` | `true` when the server marks the error as transient, such as `database_busy` |
| `url`, `method`, `specId`, `bodyText` | The request, its endpoint ID and the raw body |



A retryable failure was rolled back, so the same request can run again. Decide on `retryable`, not on a list of codes.



| Error | When | Do this |
| --- | --- | --- |
| `StackemicHttpError` | The server answers with an error status | Read `code` and `details` |
| `StackemicAbortError` | `timeoutMs` elapses or the signal aborts | Refresh before you write again |
| `StackemicNetworkError` | `fetch` fails and no wait or retry is left | Read `causeError` |
| `StackemicStartupFailedError` | The backend cannot start; it is also a `StackemicHttpError` | Read the backend log |
| `StackemicStartupTimeoutError` | No ready backend within the wait | Start the backend |
| `StackemicStreamError`, `StackemicWebSocketError` | A [Streaming and WebSockets](../06-capabilities/09-streaming-and-websockets.md) connection fails | Follow that page |
| `Unknown Stackemic endpoint: <id>` | Wrong endpoint ID | Sync the client |
| `Missing path parameters for <id>` | No `pathParams` | Pass them |
| `Query parameter <name> for <id> must be a scalar value` | An object or list as a query value | Pass a string, number or boolean |



The named classes come from `@lunisticai/stackemic/browser`.

## Cancel or time out a request

```ts
import { TaskStack } from "stackemic";

const controller = new AbortController();
const tasks = TaskStack.get({ done: false }, { signal: controller.signal, timeoutMs: 5_000 });
controller.abort();

await tasks.catch((error: Error) => console.log(error.name, "-", error.message));
```

```text
StackemicAbortError - Stackemic request aborted by timeout or signal
```

A cancelled write can still be saved: the server may have committed before the client stopped waiting.

## Retry safely

`retry.attempts` counts the first try; the default `1` means no retry. Only `GET`, `PUT` and `DELETE` are retried. A `POST` or `PATCH` is retried only with all three:

1. `retry.methods` includes the method.
2. The backend endpoint has [Idempotency](../07-plugins/05-idempotency.md) enabled.
3. The request has an `Idempotency-Key`.

```ts
import { createStackemic } from "stackemic";

export const api = createStackemic({
  retry: { attempts: 3, methods: ["GET", "POST"] },
  idempotencyKeyFactory: () => crypto.randomUUID(),
});
```

The factory runs for idempotent endpoints that have no key yet. All attempts of one call send the same key.

## Wait for the backend to start

The client sends a request again, for up to 30 seconds, when that is safe. These waits do not use `retry` attempts.



| Outcome of the request | Client action |
| --- | --- |
| `503` `runtime_not_ready` | Waits for `Retry-After`, then sends again |
| Connection refused, as Node.js reports it | Sends again, for every method |
| Network failure of a `GET`, `PUT`, `DELETE`, or of an idempotent `POST` or `PATCH` with a key | Sends again |
| `503` `runtime_startup_failed` | Throws at once |



A request that may have run, such as a `POST` without a key that lost its connection, is never sent again. A browser reports a refused connection as a plain network failure. In development, the Vite proxy answers `runtime_not_ready` while the backend is down.

Change the wait with `createStackemic({ startup: { timeoutMs: 10_000 } })`, or fail at once with `startup: false`. To show the state in your interface:

```ts
import { stackemic } from "stackemic";

const stopWatching = stackemic.connection.onStateChange((state) => {
  console.log(state); // connecting, open, reconnecting or failed
});
```

## Deploy the frontend and API

The Vite plugin forwards API routes only during development. On one origin, make your web server forward `/api` to the backend and serve the frontend files. For a separate API origin, set `baseUrl`:

```ts
import { createStackemic } from "stackemic";

export const api = createStackemic({ baseUrl: "https://api.example.com" });
```

Endpoint paths already start with `/api`, and the client does not repeat a path that `baseUrl` ends with:



| `baseUrl` | `api.TaskStack.get.url()` |
| --- | --- |
| `https://api.example.com` | `https://api.example.com/api/tasks` |
| `https://api.example.com/api/` | `https://api.example.com/api/tasks` |
| `https://api.example.com/v2` | `https://api.example.com/v2/api/tasks` |



Use a path such as `/v2` only when your proxy serves the API there. Allow the frontend origin in the backend CORS settings. Requests send no cookies by default: pass `{ credentials: "include" }` as the second argument of a method, and set CORS and cookie settings to match.

Build with the artifact of the backend that you deploy. The `projectKey` setup reads it from the cache of the build machine; for a file or URL source, see [Serve and sync client artifacts](../06-capabilities/11-client-artifacts.md). 

Expose the artifact endpoint only to callers who may read that metadata.

## Options



| `createStackemic` option | Default | Effect |
| --- | --- | --- |
| `baseUrl` | the artifact's `base_url` | API address |
| `defaultHeaders` | none | Headers of every request |
| `timeoutMs` | none | Time limit of each attempt |
| `retry` | `attempts: 1` | Also `methods`, `statuses` (`429, 500, 502, 503, 504`), `baseDelayMs` (100), `maxDelayMs` (1500) |
| `startup` | `timeoutMs: 30000` | Startup wait; `false` turns it off |
| `idempotencyKeyFactory` | none | `({ id, spec, init }) => key` |
| `interceptors` | none | `beforeRequest` (may return a new `init`), `afterResponse` (success only), `onError` |
| `fetchImpl` | `globalThis.fetch` | Your `fetch` |
| `websocket` | none | Settings of WebSocket subscriptions |
| `allowInsecureHttp` | `false` | Permits an `http:` `baseUrl` in a browser; without it, only localhost |
| `allowBodyOnGet` | `false` | Permits a body on `GET` |



The second argument of a method takes `headers`, `timeoutMs`, `signal` and other `fetch` settings. Their defaults are `credentials: "omit"`, `redirect: "error"` and `referrerPolicy: "no-referrer"`. Each method also has `.url()`, and `parseRateLimit(response)` reads the `x-ratelimit-*` headers.
