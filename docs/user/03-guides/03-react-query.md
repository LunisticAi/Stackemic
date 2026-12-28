# Use the client with React Query

Show Stackemic data in React with loading state, caching and refresh after a save. The `StackemicTanstack` plugin adds typed query helpers to the generated `stackemic` module.

## Install the plugin

Keep the chapter 1 `tracker` backend of [Build the tracker frontend](../02-tutorial/02-frontend.md) running. From the `tracker` directory:

```bash
npm create vite@latest frontend-react -- --template react-ts
cd frontend-react
npm install
npm install @lunisticai/stackemic @lunisticai/stackemic-tanstack @tanstack/react-query
```

Use matching Stackemic package versions. For a source checkout, install both as tarballs ([Install from a source checkout](../01-start/03-install-from-source-checkout.md)): a `file:` link loads a second copy of TanStack Query.

```ts title="vite.config.ts"
import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";
import { StackemicTanstack } from "@lunisticai/stackemic-tanstack";
import { stackemic } from "@lunisticai/stackemic/vite";

export default defineConfig({
  plugins: [
    stackemic({ projectKey: "tracker", plugins: [StackemicTanstack] }),
    react(),
  ],
});
```

## Show a list and add to it

`queryOptions` takes an endpoint ID, `<Stack>_<method>`, with an underscore. Replace `src/App.tsx`, then run `npm run dev`:

```tsx title="src/App.tsx"
import {
  QueryClient, QueryClientProvider, useMutation, useQuery, useQueryClient,
} from "@tanstack/react-query";
import { TaskStack, invalidate, queryOptions } from "stackemic";

const queryClient = new QueryClient();

function Tasks() {
  const cache = useQueryClient();
  // Keep the options in a variable: a nested call can exceed TypeScript's limits.
  const options = queryOptions("Task_get");
  const tasks = useQuery(options);
  const create = useMutation({
    mutationFn: (title: string) => TaskStack.post({ title }),
    onSuccess: () => invalidate(cache, "Task_get"), // load the list again
  });

  return <main>
    <form onSubmit={(event) => {
      event.preventDefault();
      const form = event.currentTarget;
      const title = String(new FormData(form).get("title") ?? "").trim();
      if (title) create.mutate(title, { onSuccess: () => form.reset() });
    }}>
      <input name="title" aria-label="Task title" required maxLength={200} />
      <button disabled={create.isPending}>Add task</button>
    </form>
    {tasks.isPending && <p role="status">Loading…</p>}
    {tasks.isError && <p role="alert">{tasks.error.message}</p>}
    {create.isError && <p role="alert">{create.error.message}</p>}
    <ul>{tasks.data?.map((task) =>
      <li key={task.id}>{task.title}: {task.done ? "Done" : "Open"}</li>,
    )}</ul>
  </main>;
}

export default function App() {
  return <QueryClientProvider client={queryClient}><Tasks /></QueryClientProvider>;
}
```

With one saved task, the page shows the list, and the new task after **Add task**, without a reload:

```text
Buy oat milk: Open        ── Add task "Book dentist" ──▶   Buy oat milk: Open
                                                           Book dentist: Open
```

A save refreshes only the queries that you invalidate.

## Check the types

The browser page runs without type declarations. The `stackemic-client` CLI takes no plugin, so write them
with a script:

```js title="sync-client.mjs"
import { sync } from "@lunisticai/stackemic/node";
import { StackemicTanstack } from "@lunisticai/stackemic-tanstack";

await sync({
  projectKey: "tracker",
  outDir: "src/stackemic",
  plugins: [StackemicTanstack],
});
```

Run `node sync-client.mjs` while the backend runs, then `npm run build` to check the types. Sync again
when the backend contract changes; the running Vite server reloads the page by itself.

## Refresh filtered lists

The cache key holds the endpoint ID, the path parameters and the query parameters:

```ts
import { helpers } from "stackemic";

console.log(helpers.queryKey("Task_get"));
console.log(helpers.queryKey("Task_get", { query: { done: false } }));
```

```json
["stackemic","Task_get",null,null]
["stackemic","Task_get",null,{"done":false}]
```

So `invalidate(cache, "Task_get")` refreshes only the unfiltered list: a list made with `queryOptions("Task_get", { query: { done: false } })` stays old. Pass the same filter to `invalidate`, or refresh every variant with the two-part key. In `App.tsx`:

```ts
import type { QueryClient } from "@tanstack/react-query";

export function refreshAllTaskLists(cache: QueryClient) {
  return cache.invalidateQueries({ queryKey: ["stackemic", "Task_get"] });
}
```

## Save with mutation options

`mutationOptions` supplies the `mutationFn`. Its variable is `{ init }`: helpers take the request in `init`, not the flat input of `TaskStack.post`.

```tsx
import { useMutation, useQueryClient } from "@tanstack/react-query";
import { invalidate, mutationOptions } from "stackemic";

export function useCompleteTask() {
  const cache = useQueryClient();
  const options = mutationOptions("Task_complete");
  return useMutation({
    ...options,
    onSuccess: () => invalidate(cache, "Task_get"),
  });
}

// const complete = useCompleteTask();
// complete.mutate({ init: { body: { id: 1 } } });
```

## Load a list before its screen

```ts
import type { QueryClient } from "@tanstack/react-query";
import { prefetch } from "stackemic";

export function warmOpenTasks(cache: QueryClient) {
  return prefetch(cache, "Task_get", { query: { done: false } });
}
```

A later `useQuery` with the same ID and filter starts from this data.

## Send a token and cancel requests

The helpers that you import use the default client. For a token, take the helpers from a configured client:

```ts
import { createStackemic } from "stackemic";

export function apiFor(token: string) {
  return createStackemic({ defaultHeaders: { Authorization: `Bearer ${token}` } });
}
// useQuery(apiFor(token).queryOptions("Task_get"))
```

Keys hold no credentials. When the signed-in user changes, call `queryClient.clear()` or use a new `QueryClient`.

`queryOptions` does not pass the React Query abort signal to the request, so a cancelled query does not stop the `fetch`. Pass the signal yourself:

```ts
import { TaskStack, queryOptions } from "stackemic";

const options = queryOptions("Task_get");
export const cancellableTasks = {
  ...options,
  queryFn: ({ signal }: { signal: AbortSignal }) => TaskStack.get({}, { signal }),
};
```

## Helpers

The generated module exports these, and `createStackemic(...)` returns them too. `init` holds `query`, `pathParams` such as `{ id: 7 }`, `body`, `headers`, `timeoutMs` and `fetch` options.



| Helper | Result |
| --- | --- |
| `queryOptions(id, init?)` | `queryKey` and `queryFn` for `useQuery` |
| `mutationOptions(id)` | `mutationFn` for `useMutation`; call `mutate({ init })` |
| `invalidate(cache, id, init?)` | Invalidates the queries that match the key of `id` and `init` |
| `prefetch(cache, id, init?)` | Loads the data into the cache |
| `helpers.queryKey(id, init?)` | `["stackemic", id, pathParams, query]`, with `null` for none |



An endpoint with a path parameter needs `pathParams` in `init`, or the request fails with `Missing path parameters for <id>`. Errors, timeouts and retries are in [Configure client requests and deployment](05-client-requests.md).
