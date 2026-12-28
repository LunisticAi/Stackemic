# Typed frontend

This Vite page lists and creates items with `ItemStack` from the generated `stackemic` module. It
contains no URL, no HTTP verb, and no copied type.

Start the backend first, as in [`../README.md`](../README.md). Then, from the repository root:

```bash
npm ci --prefix packages/clients/typescript
npm run build --prefix packages/clients/typescript

cd examples/minimal_app/frontend
npm ci
npm run sync
npm run dev
```

Open `http://localhost:5174`.

- `npm run sync` writes the TypeScript declarations of the running backend to `src/stackemic/`.
  Run it again after you change an endpoint, then run `npm run typecheck`.
- `projectKey` in `vite.config.ts` is the first argument of `Stackemic("minimal-app", ...)`. Vite
  finds the backend with it and forwards `/api`.
