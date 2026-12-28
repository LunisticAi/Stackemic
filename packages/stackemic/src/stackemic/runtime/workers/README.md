# `stackemic.runtime.workers`

Worker processes of an application: the pools of `workers.py`, and the process base of the CLI workers.

- `declarations.py` owns `api.workers.pool(...)`. It resolves the selectors once, when the application starts, and leaves WebSocket, watcher, and network endpoints in the main process.
- `source.py` loads `workers.py` next to `app.py`. It also describes how a worker loads the same application; a worker with another project root refuses to start, because a relative SQLite path would name another file.
- `process.py` spawns one process, stops it with a grace, and compares the Factory revisions of two processes. `cli_workers.py` uses it too.
- `line.py` sends numbered frames between two processes, in both directions, and answers requests of a worker.
- `wire.py` pickles requests, results, errors, model rows, and the proxies of main-process objects.
- `pool.py` leases one worker to one call. It owns the queue limit, cancel, the replacement of a lost worker, and the status.
- `remote.py` runs one admitted call from the main process: send, last policies, then `finish` or `abort`.
- `serve.py` runs that call in the worker, in one scope and one transaction, and commits only after `finish`.
- `relay.py` carries live messages, committed changes, job wakes, events, audit entries, embeddings, and plugin state to the main process.

A worker that stops before `finish` committed nothing, so the caller can retry. A worker that stops after
`finish` has an unknown outcome, and the main process never repeats the call.
