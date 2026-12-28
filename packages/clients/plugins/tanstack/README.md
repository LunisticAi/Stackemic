# @stackemic/tanstack

TanStack Query helpers for Stackemic. Install this package with matching
`@stackemic/typescript` and `@tanstack/react-query` releases, then configure
the plugin explicitly:

```bash
npm add @stackemic/typescript @stackemic/tanstack @tanstack/react-query
```

```ts
import { StackemicTanstack } from '@stackemic/tanstack'
import { stackemic } from '@stackemic/typescript/vite'

stackemic({
  projectKey: 'opera',
  plugins: [StackemicTanstack],
})
```

The plugin exposes typed query and mutation options, cache keys, invalidation,
and prefetch helpers without adding TanStack Query to the base browser client.
