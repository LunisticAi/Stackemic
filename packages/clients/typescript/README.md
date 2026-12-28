# @lunisticai/stackemic

Type-safe JavaScript/TypeScript client tooling for Stackemic. This package consumes strict
`stackemic.artifacts.json` payloads and exposes a strict runtime SDK.

Published artifacts include the repository `LICENSE` and share the repository version.

## Quick Start

```bash
npm add -D @lunisticai/stackemic
```

Use the Vite plugin with the same explicit project key as the backend:

```ts
// vite.config.ts
import { defineConfig } from 'vite'
import react from '@vitejs/plugin-react'
import { StackemicTanstack } from '@lunisticai/stackemic-tanstack'
import { stackemic } from '@lunisticai/stackemic/vite'

export default defineConfig({
  plugins: [
    stackemic({
      projectKey: 'opera',
      plugins: [StackemicTanstack],
    }),
    react(),
  ],
})
```

This is the canonical local DX:

- backend identity is `Stackemic('opera', ...)`
- frontend resolves artifacts with `stackemic({ projectKey: 'opera' })`
- both processes share the Stackemic cache by default, including
  `%LOCALAPPDATA%\stackemic\Cache` on Windows; `STACKEMIC_CACHE_DIR` overrides that root for both
  environments

Strict V3 stores root identity in `application`. Required `applications` contains child applications only, so `{}` is valid for a root-only app. Missing and non-object registries fail with separate errors. Invalid project-cache errors report selected path, cache root, and SHA-256 digest so sync and Vite inputs can be compared directly.

Installing the package from a git commit with a `path:/packages/clients/typescript` subdirectory runs the package `prepack` script and builds `dist` from the installed commit. Local `file:` directory installation links the source directory and does not build, so run `npm run build` first. Consumers never need to trust an old ignored `dist` directory.

Dev-server startup is strict but resilient:

- `vite serve` waits for `projects/<project_key>/clients.json` and the artifact that it names for the client, until the backend is ready
- `vite serve` forwards the artifact route prefixes (for example `/api`) to the live backend that registered for the project key in the per-user runtime registry (`STACKEMIC_RUNTIME_REGISTRY_DIR`, else `<user cache>/stackemic/runtimes`) in dev mode; no `server.proxy`, backend URL, or CORS setting is needed, and requests answer JSON `503` with the code `runtime_not_ready` and `Retry-After: 1` while no backend for the key is registered or while it refuses connections; generated clients wait for the backend (see Startup waits below)
- `vite build` still fails fast if that cache entry never appears
- set `startRuntime: true` to make `vite serve` start the application runtime of `projectKey` with
  `stackemic launch <projectKey> asgi` on a free loopback port; the plugin uses the `stackemic` CLI of
  the backend `.venv` (found from the cached `project_root` or above the Vite root) or from `PATH`,
  forwards to that listener, keeps the launcher across restarts, and stops it when the dev server
  closes; without `startRuntime` the plugin starts nothing
- set `startupMaxWaitMs` explicitly if you want a bounded dev wait
- generated Vite code, declarations, and synced files omit `generated_at` and `etag`, so two fresh caches of one unchanged application produce byte-identical output

## Package boundaries

The package root is not exported. Use one explicit environment boundary:

- `@lunisticai/stackemic/browser` for the fetch runtime, bundle types, errors,
  strict validation, and SSE support
- `@lunisticai/stackemic/node` for sync, cache, declaration, and watcher APIs
- `@lunisticai/stackemic/sdk` for generic client-plugin authoring contracts
- `@lunisticai/stackemic/vite` for the Vite plugin
- `@lunisticai/stackemic-tanstack` for the optional TanStack Query plugin
- `@lunisticai/stackemic-webmcp` for the optional WebMCP plugin

WebMCP selection is explicit in the Python application:

```python
from stackemic import Stackemic
from stackemic.adapters.starlette import StarletteAdapter
from stackemic.adapters.webmcp import WebMCPAdapter

api = Stackemic(
    "opera",
    stacks=[Item],
    adapters=[StarletteAdapter(), WebMCPAdapter()],
)
# In webmcp.py, export this named surface for installed applications.
webmcp = api.webmcp.surface("public", endpoints=["Item.list"])
```

Register the same named surface in Vite:

```ts
import { webmcp } from '@lunisticai/stackemic-webmcp'

stackemic({
  projectKey: 'opera',
  plugins: [webmcp({ surface: 'public' })],
})
```

An omitted or empty Python `endpoints` list exposes no tools. Browser configuration cannot widen the backend allowlist. Registration is SSR-safe, feature-detects `document.modelContext`, forwards tool calls through the existing HTTP client, and exposes `ready` plus idempotent `dispose()`. WebMCP is a Community Group draft and needs a supporting secure browser context.

Browser output has no Node filesystem, cache, sync, or watcher edge. TanStack
Query is an optional peer and is not part of the browser entry by default.
Builds clean `dist` before emitting these entry points.

Sync strict artifacts directly from runtime:

```bash
npx stackemic-client sync \
  --artifact-url http://127.0.0.1:8000/_stackemic/artifacts \
  --out frontend/.stackemic
```

Supported live runtime discovery assumes loopback local runtime boot with automatic identity resolution; explicit `project_key` and `project_root` remain available as overrides. An installed runtime always registers its own internal address; `runtime_origin` sets the address only for a server that you start yourself.

Offline sync is also supported:

```bash
npx stackemic-client sync --artifacts-file ./stackemic.artifacts.json --out frontend/.stackemic
```

Local cache sync is supported when the backend already generated artifacts for the same `project_key`:

```bash
npx stackemic-client sync --project opera --out frontend/.stackemic
```

The sync command writes:

- `stackemic.artifacts.json` - strict SDK payload (`version: 3`) with application registry, endpoints, stacks, exports, models, schemas, and configured client surfaces.
- `stackemic.d.ts` - ambient declarations for `stackemic` and `virtual:stackemic`; plugin declarations come from configured client plugin descriptors.
- With `--emit-module esm`: `client.mjs` and `client.d.mts` - the runtime client module for builds without Vite, and its declarations.
- With `--emit-module cjs`: `client.cjs` and `client.d.cts` - the same module for CommonJS builds, including `module: "commonjs"` with node10 resolution.

Each absolute `application.root` is written relative to the output directory, so the files are identical on every checkout. `--check` writes nothing; it exits 1 and names each file that differs from the artifacts.

Strict V3 is exact and fail-closed: application ID/root, canonical
`module:Class` model IDs, stack membership, endpoint references, export targets,
request/response schemas, and response transports must agree. Artifacts are
deeply readonly in TypeScript. The client does not guess a missing result type
or export name: it stops with an error.

## Complete application composition

Use one frontend `projectKey`: the root Stackemic project key. Merged child stacks use the root runtime and stay top-level. Preserved children keep private runtime keys and appear below `apps`:

```ts
import { ItemStack, apps } from 'stackemic'

await ItemStack.list()
await apps.billing.InvoiceStack.list()
```

Root synchronization refreshes preserved child artifacts and embeds their strict contracts. Generated clients apply preserved mount paths. Frontend configuration must not repeat child project keys or `/apps/<name>` paths.

Usage in generated-client tooling:

```ts
import artifacts from './stackemic.artifacts.json'
import { createStackemicClient } from '@lunisticai/stackemic/browser'

export const stackemic = createStackemicClient(artifacts)
export const { client, plugin, ItemStack } = stackemic
```

The generated Vite module exposes the app-facing typed factory:

```ts
import { createStackemic, stackemic } from 'stackemic'

const tenant = createStackemic({
  baseUrl: 'https://tenant.example.com/api',
  defaultHeaders: { Authorization: `Bearer ${token}` },
  timeoutMs: 5_000,
  retry: { attempts: 3, methods: ['GET'] },
})

await tenant.ItemStack.list()
await stackemic.ItemStack.list()
```

The generated `stackemic` value is the default `createStackemic()` instance.
Each factory call retains exact artifact-derived endpoint and plugin typing and
forwards all client options, including custom fetch, interceptors,
`allowInsecureHttp`, and `allowBodyOnGet`.

Generated stack methods take flat endpoint input first and per-request transport options second:

```ts
await ItemStack.create(
  { name: 'Widget', headers: 'domain-field-value' },
  {
    headers: { Authorization: `Bearer ${token}` },
    timeoutMs: 1000,
  },
)
```

Domain fields never collide with request options, including fields named `body`, `query`, `pathParams`, `headers`, `method`, `signal`, or `timeoutMs`. Use `client.request(endpointId, { pathParams, query, body })` only when you intentionally need the low-level transport envelope.

## API

```ts
import { sync } from '@lunisticai/stackemic/node'

const { changed, drifted } = await sync({
  projectKey: 'opera',
  outDir: 'frontend/.stackemic',
  emitModule: 'esm',
})
```

For CLI usage, run `npx stackemic-client --help`.

## Interceptors

```ts
const stackemic = createStackemicClient(artifacts, {
  interceptors: {
    beforeRequest: ({ init }) => ({
      ...init,
      headers: { ...init?.headers, Authorization: `Bearer ${getToken()}` },
    }),
    afterResponse: ({ response }) =>
      console.debug('rate-limit', response.headers.get('x-ratelimit-remaining')),
    onError: ({ error }) => console.error(error),
  },
})
```

## Timeouts and retries

```ts
const stackemic = createStackemicClient(artifacts, {
  timeoutMs: 5000,
  retry: { attempts: 3, statuses: [429, 500, 503], methods: ['GET'] },
})
await stackemic.client.request('User.by_id', {
  pathParams: { user_id: 'u1' },
  timeoutMs: 1000,
})
```

Retries default to `GET`, `PUT`, and `DELETE`. `POST` and `PATCH` retries require strict endpoint idempotency metadata and one stable `Idempotency-Key`. Generated clients can create that key once per logical request:

```ts
const stackemic = createStackemicClient(artifacts, {
  retry: { attempts: 3, methods: ['POST'] },
  idempotencyKeyFactory: () => crypto.randomUUID(),
})
```

An explicit `Idempotency-Key` in request headers also remains stable across retries. Unsafe mutations without endpoint idempotency metadata are never retried, even when `methods` includes `POST` or `PATCH`.

## Startup waits

A request sent while the runtime starts waits for it, for up to 30 seconds by default. The client sends the request again only when it did not run: a `503` with the code `runtime_not_ready` (the delay follows `Retry-After`), a refused connection, or a fetch network failure of a `GET`, `PUT`, or `DELETE`, or of a `POST` or `PATCH` with an `Idempotency-Key`. These waits do not use `retry` attempts.

```ts
const stackemic = createStackemicClient(artifacts, { startup: { timeoutMs: 10_000 } })
stackemic.connection.onStateChange((state) => console.debug('backend', state))
```

`runtime_startup_failed` throws `StackemicStartupFailedError` (a `StackemicHttpError`) at once. A wait that ends without a ready runtime throws `StackemicStartupTimeoutError`. `startup: false` fails fast. `connection.state` is `connecting`, `open`, `reconnecting`, or `failed`.

## SSE

An endpoint with `response_transport: "sse"` returns a typed
`StackemicEventStream<T>`, not buffered JSON:

```ts
import { StackemicStreamError } from '@lunisticai/stackemic/browser'
import { EventStack } from 'stackemic'

const stream = await EventStack.follow({ topic: 'orders' })
try {
  for await (const event of stream) {
    console.log(event.data)
  }
} catch (error) {
  if (error instanceof StackemicStreamError) {
    console.error(error.event.data)
  }
}

await stream.cancel('done')
```

Streams are single-consumer async iterables. Public cancellation aborts the
request and releases the reader; iterator return/throw, natural EOF, and server
errors also finalize the reader. The parser preserves multiline events and
unterminated final events. JSON, text, binary, and `204` endpoints resolve to
their exact schema-derived value, `string`, `ArrayBuffer`, and `undefined`
types respectively.
