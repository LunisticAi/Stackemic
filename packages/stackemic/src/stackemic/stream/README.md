# Stream

Combine `@STREAM` with `@GET` or `@POST`, in either order, to declare an SSE response. Other HTTP methods are rejected.

`from stackemic import Stream` exposes state scoped to one active streaming response. Dictionary access and `state`, `get`, `setdefault`, `update`, and `clear` preserve values across yields. Each response starts with empty state. Normal completion, failure, and cancellation restore the caller context. Access outside an active streaming response raises `RuntimeError`.
