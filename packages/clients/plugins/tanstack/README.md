# @lunisticai/stackemic-tanstack

TanStack Query helpers for Stackemic. Install this package with matching
`@lunisticai/stackemic` and `@tanstack/react-query` releases, then configure
the plugin explicitly:

```bash
npm add @lunisticai/stackemic @lunisticai/stackemic-tanstack @tanstack/react-query
```

```ts
import { StackemicTanstack } from '@lunisticai/stackemic-tanstack'
import { stackemic } from '@lunisticai/stackemic/vite'

stackemic({
  projectKey: 'opera',
  plugins: [StackemicTanstack],
})
```

The plugin exposes typed query and mutation options, cache keys, invalidation,
and prefetch helpers without adding TanStack Query to the base browser client.
