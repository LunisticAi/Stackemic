# @lunisticai/stackemic-webmcp

WebMCP client-surface plugin for Stackemic. Install it with the base
`@lunisticai/stackemic` client, then activate one named server surface:

```bash
npm add @lunisticai/stackemic @lunisticai/stackemic-webmcp
```

```ts
import { webmcp } from '@lunisticai/stackemic-webmcp'
import { stackemic } from '@lunisticai/stackemic/vite'

stackemic({
  projectKey: 'opera',
  plugins: [webmcp({ surface: 'public' })],
})
```

The plugin validates its selected artifact surface before browser registration,
forwards tool calls through the base HTTP client, and exposes `ready` and
idempotent `dispose()` lifecycle methods.

The package requires strict top-level Stackemic artifact version 3. An older or
newer top-level artifact fails with `Unsupported artifact version: ...`. The
owner envelope must separately use `client_surfaces.webmcp.version: 1`; a
missing, malformed, or other-version envelope fails with
`Invalid client_surfaces.webmcp`. A selected surface absent from that artifact
fails with `WebMCP surface is not present in artifacts: ...`, before
`document.modelContext.registerTool` is called. The selected surface also fails
closed when it references an unknown or ineligible endpoint.

`dispose()` is safe to call repeatedly. It aborts pending registration and
causes registration failure cleanup to abort the same controller. Tool
execution forwards its caller's `AbortSignal`; when no caller signal exists,
it uses the controller signal.
