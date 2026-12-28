# `stackemic.runtime.network.blobs`

Content-addressed file transfer between the nodes of a network. A blob is named by the SHA-256 and the size of its bytes (`BlobRef`).

- `store.py` (`BlobStore`) owns the private blob directory (`objects/`, `pieces/`, `partial/`, `tmp/`), the read-only installed objects, and the `_stackemic_blobs` records. File methods and record writes (`record`, `forget`) run in threads; record reads (`visible`, `grant`) run on the event loop thread.
- `service.py` (`BlobService`) owns per-blob locks, `put`, `has`, `path`, `delete`, `fetch`, and the `blob.read` and `blob.pieces` handlers. `fetch` gets the piece list from up to three peers and trusts the list that most of them return, then reads pieces from up to `blob_fetch_peers` peers at once (`download.py::PieceFetch`), checks each piece against the list, and checks the SHA-256 of the whole blob before it becomes visible. `BlobAPI` refuses `put`, `fetch`, `put_tree`, `fetch_tree`, `pin`, `unpin`, and `delete` inside an open write transaction (`NetworkTransactionError`). `fetch` asks the holders of the holder index first.
- `download.py` owns `choose_piece_list` (the piece list that most peers return), `PieceFetch` (workers that read verified pieces from many peers and write them at their offset), and `Failures` (why a fetch ran out of peers).
- `collections.py` owns `put_tree` (files, then the manifest blob), `fetch_tree` (staged, all-or-nothing materialization into a destination that does not exist), and `read_collection` (a manifest held locally).
- The holder index is the replicated framework table `_stackemic_blob_holders` (policy `owner`). Only `BlobStore.record` and `BlobStore.forget` write it. A pinned record (`pin`, `unpin`) protects its digest from `collect_garbage`, which with `Network(blob_store_max_bytes=...)` deletes the oldest unpinned digest that another node still holds, and never the only copy.

A record is keyed by `(sha256, tenant)`, where the tenant `""` means every member may read the blob. A fetch records a blob under the tenant of the answer, never wider. `BlobAPI` in `api.py` is the only reader of the current tenant.
