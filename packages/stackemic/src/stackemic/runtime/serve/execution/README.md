# stackemic.runtime.serve.execution

Transport-neutral execution helpers for Stackemic.

This package owns request/result types, payload coercion and normalization, session lifecycle management, execution orchestration, and streaming execution logic. Transport adapters should only adapt incoming requests into `ExecutionRequest` and render `ExecutionResult` or `ExecutionStream` back to the framework.

Synchronous handlers run on bounded `SyncWorkerRegistry` threads. Deadlines, client disconnects, and shutdown only request a cooperative stop through `ExecutionCancellation`; the runtime never interrupts a handler thread, and a detached worker keeps its slot until it returns.
