# Build the tracker frontend

You add a browser interface to the `tracker` application of
[Build your first application: the task tracker](01-first-app.md): list, add, and complete tasks. The
browser code calls generated TypeScript methods, so it has no URL and no copied
task type.

```text
┌──────────────────┐        ┌──────────────┐        ┌──────────────────┐
│ browser          │ /api/* │ Vite dev     │ /api/* │ tracker backend  │
│ TaskStack.get()  │───────▶│ server       │───────▶│ port 8000        │
│ TaskStack.post() │        └──────▲───────┘        └────────┬─────────┘
└──────────────────┘               │ reads the contract      │ publishes
                                   └────── Stackemic cache ◀─┘
```

The backend publishes its contract to a local cache; Vite reads it and forwards
the calls. With `mode="dev"`, the backend also records its address there.

Keep the chapter 1 backend running with its `tracker.db`, which holds the
completed task “Buy oat milk”. Do not replace `app.py`. Do this lesson before
chapter 4, which renames the generated `TaskStack`.

## Create the frontend

You need Node.js `>=24.18 <25` and npm `>=11.5.1 <12`. From `tracker`:

```bash
npm create vite@latest frontend -- --template vanilla-ts
cd frontend
npm install
npm install @stackemic/typescript
```

The backend and client packages must describe the same artifact contract.

## Connect Vite to the same application

Create `frontend/vite.config.ts`:

```ts title="vite.config.ts"
import { defineConfig } from "vite";
import { stackemic } from "@stackemic/typescript/vite";

export default defineConfig({
  plugins: [stackemic({ projectKey: "tracker" })],
});
```

`projectKey` is the first argument of `Stackemic("tracker", ...)`. You set no
backend URL, port, or CORS rule. Then generate the types for your editor, with
the backend running:

```bash
npx stackemic-client sync --project tracker --out src/stackemic
```

The command writes `stackemic.artifacts.json` and `stackemic.d.ts` into
`src/stackemic`. Import from `stackemic`: Vite supplies the module, and `stackemic.d.ts` supplies
its types. Do not write your own `declare module` stub.

## Build the task interface

Replace `frontend/src/main.ts` with this complete file:

```ts title="src/main.ts"
import { TaskStack } from "stackemic";

const root = document.querySelector<HTMLDivElement>("#app");
if (!root) throw new Error("Missing #app element");

root.innerHTML = `
  <h1>Tracker</h1>
  <form id="new-task">
    <label>Task title <input name="title" required maxlength="200" /></label>
    <button type="submit">Add task</button>
  </form>
  <button id="refresh" type="button">Refresh</button>
  <p id="status" role="status" aria-live="polite"></p>
  <ul id="tasks"></ul>
`;

const form = document.querySelector<HTMLFormElement>("#new-task")!;
const status = document.querySelector<HTMLParagraphElement>("#status")!;
const list = document.querySelector<HTMLUListElement>("#tasks")!;
const refresh = document.querySelector<HTMLButtonElement>("#refresh")!;

async function loadTasks(): Promise<void> {
  const tasks = await TaskStack.get();
  list.replaceChildren();
  for (const task of tasks) {
    const item = document.createElement("li");
    const label = document.createElement("span");
    label.textContent = `${task.title} — ${task.done ? "Done" : "Open"}`;
    item.append(label);
    if (!task.done) {
      const complete = document.createElement("button");
      complete.textContent = "Complete";
      complete.addEventListener("click", () => {
        void run(async () => {
          await TaskStack.complete({ id: task.id });
          await loadTasks();
        });
      });
      item.append(complete);
    }
    list.append(item);
  }
  status.textContent = tasks.length ? `${tasks.length} task(s)` : "No tasks yet";
}

async function run(action: () => Promise<void>): Promise<void> {
  const controls = root!.querySelectorAll<HTMLInputElement | HTMLButtonElement>(
    "input, button",
  );
  controls.forEach((control) => { control.disabled = true; });
  status.textContent = "Loading…";
  try {
    await action();
  } catch (error) {
    status.textContent = error instanceof Error ? error.message : "Request failed";
  } finally {
    controls.forEach((control) => { control.disabled = false; });
  }
}

form.addEventListener("submit", (event) => {
  event.preventDefault();
  const title = String(new FormData(form).get("title") ?? "").trim();
  if (!title) {
    status.textContent = "Enter a task title";
    return;
  }
  void run(async () => {
    await TaskStack.post({ title });
    form.reset();
    await loadTasks();
  });
});

refresh.addEventListener("click", () => { void run(loadTasks); });
void run(loadTasks);
```



| Browser call | Python method | Result |
| --- | --- | --- |
| `TaskStack.get()` | `get` | Typed task rows |
| `TaskStack.post({ title })` | `post` | Creates a row |
| `TaskStack.complete({ id })` | `complete` | Marks the row done |



While a request runs, the controls are disabled. If a write succeeds but the
reload fails, the task is saved: click Refresh before you write again.
`textContent` shows saved user input as text.

## Run and verify

From `frontend`:

```bash
npm run dev
```

Open the URL that Vite prints. The page shows:

```text
Tracker
Task title [          ] [Add task]
[Refresh]
1 task(s)
  Buy oat milk — Done
```

Add “Book dentist” and reload the browser. The backend saved it:

```text
2 task(s)
  Buy oat milk — Done
  Book dentist — Open [Complete]
```

Leave it open: the CLI chapter completes it. Then check the production build
from a second terminal in `frontend`, with the backend running:

```bash
npm run build
```

The built files have no dev forwarding. For production routing, read
[Configure client requests and deployment](../03-guides/05-client-requests.md).

## Change the backend contract

```text
edit app.py ──▶ restart tracker-serve ──▶ new contract ──▶ Vite reloads
```

The running dev server follows a changed contract. It restarts itself only when
the route prefixes of the contract change. It logs an invalid contract and keeps the last
valid one.

- The plugin watches the cache, not your Python files.
- Run `stackemic-client sync` again to update the types, then rebuild to find
  calls that do not match.
- Start the two processes in either order. A backend that restarts on another
  port needs no Vite restart.

## Plugin options



| Option | Default | Effect |
| --- | --- | --- |
| `projectKey` | required | Selects the backend |
| `client` | the default client | Selects a client that `clients.py` declares |
| `plugins` | none | Client plugins, such as TanStack Query |
| `verbose` | `true` unless `NODE_ENV` is `production` | Logs what the plugin does |
| `startupMaxWaitMs` | no limit for `dev`, `15000` for `build` | How long to wait for the contract |
| `retryDelayMs` | `250` | Time between two cache reads while it waits |
| `startRuntime` | `false` | Starts the installed backend with the dev server |



The details are in [Serve and sync client artifacts](../06-capabilities/11-client-artifacts.md).

## If it fails

Until a backend is ready, Vite answers `503` with `runtime_not_ready`. The
generated client sends the request again for up to 30 seconds.



| You see | Why | Do this |
| --- | --- | --- |
| `No cached artifacts for projectKey tracker yet` | The cache has no contract | Start the backend; match `projectKey`, and `STACKEMIC_CACHE_DIR` if you set it |
| TypeScript cannot find `stackemic` | The declaration is missing or not included | Run sync again; `tsconfig.json` must include `src` |
| `npm run build` reports `artifacts for projectKey "tracker" were not found` | No contract in the cache after 15 seconds | Start the backend, then build |
| `StackemicStartupTimeoutError` | No backend became ready in time | Start the backend in dev mode with the same `projectKey` |



## Continue with the same tasks

[Design operator and audit CLIs](03-cli.md) uses the same rows from the terminal. Skip
its `task add` command if you added “Book dentist” here. Read the client concepts
in [JavaScript and TypeScript client](../04-basics/02-javascript-client.md), or add React query caching
with [Use the client with React Query](../03-guides/03-react-query.md).
