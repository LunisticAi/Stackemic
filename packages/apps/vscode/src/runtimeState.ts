export type WorkspaceRuntimePhase =
  "stopped" | "starting" | "running" | "stopping" | "failed";

export type ObservedClientPhase = "stopped" | "starting" | "running" | "failed";

export interface DisposableLike {
  dispose(): void;
}

export interface WorkspaceRuntimeSnapshot {
  readonly key: string;
  readonly name: string;
  readonly phase: WorkspaceRuntimePhase;
  readonly error?: string;
  readonly revision: number;
}

export interface WorkspaceRuntimeEvent {
  readonly previous: WorkspaceRuntimeSnapshot;
  readonly current: WorkspaceRuntimeSnapshot;
  readonly source: "operation" | "client";
}

export interface WorkspaceRuntimeAdapter<Client> {
  create(): Client;
  start(client: Client): Promise<void>;
  stop(client: Client): Promise<void>;
  observe(
    client: Client,
    listener: (phase: ObservedClientPhase) => void,
  ): DisposableLike;
}

export interface WorkspaceRuntimeBatchResult {
  readonly running: number;
  readonly failures: ReadonlyArray<WorkspaceRuntimeSnapshot>;
}

type RuntimeListener = (event: WorkspaceRuntimeEvent) => void;

function errorMessage(error: unknown): string {
  return error instanceof Error ? error.message : String(error);
}

export class WorkspaceRuntimeController<Client> {
  private client: Client | undefined;
  private clientStateSubscription: DisposableLike | undefined;
  private operation = Promise.resolve();
  private readonly listeners = new Set<RuntimeListener>();
  private current: WorkspaceRuntimeSnapshot;

  constructor(
    readonly key: string,
    readonly name: string,
    private readonly adapter: WorkspaceRuntimeAdapter<Client>,
  ) {
    this.current = { key, name, phase: "stopped", revision: 0 };
  }

  get snapshot(): WorkspaceRuntimeSnapshot {
    return this.current;
  }

  get activeClient(): Client | undefined {
    return this.current.phase === "running" ? this.client : undefined;
  }

  onDidChange(listener: RuntimeListener): DisposableLike {
    this.listeners.add(listener);
    return { dispose: () => this.listeners.delete(listener) };
  }

  start(): Promise<WorkspaceRuntimeSnapshot> {
    return this.enqueue(() => this.startNow());
  }

  stop(): Promise<WorkspaceRuntimeSnapshot> {
    return this.enqueue(() => this.stopNow());
  }

  restart(): Promise<WorkspaceRuntimeSnapshot> {
    return this.enqueue(async () => {
      await this.stopNow();
      return this.startNow();
    });
  }

  private enqueue<T>(action: () => Promise<T>): Promise<T> {
    const next = this.operation.catch(() => undefined).then(action);
    this.operation = next.then(
      () => undefined,
      () => undefined,
    );
    return next;
  }

  private async startNow(): Promise<WorkspaceRuntimeSnapshot> {
    if (this.current.phase === "running") {
      return this.current;
    }
    if (this.client) {
      await this.stopNow();
    }

    this.transition("starting", undefined, "operation");
    const client = this.adapter.create();
    this.client = client;
    this.clientStateSubscription = this.adapter.observe(client, (phase) =>
      this.applyClientPhase(phase),
    );
    try {
      await this.adapter.start(client);
      if (this.current.phase === "starting") {
        this.transition("running", undefined, "operation");
      }
      const completed = this.snapshot;
      if (completed.phase !== "running") {
        throw new Error(
          completed.error || "Language client stopped before startup completed",
        );
      }
      return this.current;
    } catch (error) {
      this.disposeClientStateSubscription();
      this.client = undefined;
      this.transition("failed", errorMessage(error), "operation");
      throw error;
    }
  }

  private async stopNow(): Promise<WorkspaceRuntimeSnapshot> {
    const client = this.client;
    if (!client) {
      this.transition("stopped", undefined, "operation");
      return this.current;
    }

    this.transition("stopping", undefined, "operation");
    try {
      await this.adapter.stop(client);
      this.disposeClientStateSubscription();
      this.client = undefined;
      this.transition("stopped", undefined, "operation");
      return this.current;
    } catch (error) {
      this.transition("failed", errorMessage(error), "operation");
      throw error;
    }
  }

  private applyClientPhase(phase: ObservedClientPhase): void {
    if (phase === "starting") {
      this.transition("starting", undefined, "client");
      return;
    }
    if (phase === "running") {
      this.transition("running", undefined, "client");
      return;
    }
    if (phase === "failed") {
      this.transition("failed", "Language client failed to start", "client");
      return;
    }
    if (this.current.phase === "stopping" || this.current.phase === "stopped") {
      this.transition("stopped", undefined, "client");
      return;
    }
    this.transition("failed", "Language client stopped unexpectedly", "client");
  }

  private transition(
    phase: WorkspaceRuntimePhase,
    error: string | undefined,
    source: WorkspaceRuntimeEvent["source"],
  ): void {
    if (this.current.phase === phase && this.current.error === error) {
      return;
    }
    const previous = this.current;
    this.current = {
      key: this.key,
      name: this.name,
      phase,
      ...(error ? { error } : {}),
      revision: previous.revision + 1,
    };
    const event = { previous, current: this.current, source };
    for (const listener of this.listeners) {
      listener(event);
    }
  }

  private disposeClientStateSubscription(): void {
    this.clientStateSubscription?.dispose();
    this.clientStateSubscription = undefined;
  }
}

export class WorkspaceRuntimeRegistry<Client> {
  private readonly controllers = new Map<
    string,
    WorkspaceRuntimeController<Client>
  >();
  private readonly controllerSubscriptions = new Map<string, DisposableLike>();
  private readonly listeners = new Set<RuntimeListener>();

  register(
    key: string,
    name: string,
    adapter: WorkspaceRuntimeAdapter<Client>,
  ): WorkspaceRuntimeController<Client> {
    const existing = this.controllers.get(key);
    if (existing) {
      return existing;
    }
    const controller = new WorkspaceRuntimeController(key, name, adapter);
    this.controllers.set(key, controller);
    this.controllerSubscriptions.set(
      key,
      controller.onDidChange((event) => {
        for (const listener of this.listeners) {
          listener(event);
        }
      }),
    );
    return controller;
  }

  get(key: string): WorkspaceRuntimeController<Client> | undefined {
    return this.controllers.get(key);
  }

  snapshots(): ReadonlyArray<WorkspaceRuntimeSnapshot> {
    return [...this.controllers.values()].map(
      (controller) => controller.snapshot,
    );
  }

  onDidChange(listener: RuntimeListener): DisposableLike {
    this.listeners.add(listener);
    return { dispose: () => this.listeners.delete(listener) };
  }

  async startAll(
    keys: ReadonlyArray<string>,
  ): Promise<WorkspaceRuntimeBatchResult> {
    const controllers = keys.map((key) => {
      const controller = this.controllers.get(key);
      if (!controller) {
        throw new Error(`Workspace runtime is not registered: ${key}`);
      }
      return controller;
    });
    await Promise.allSettled(
      controllers.map((controller) => controller.start()),
    );
    const snapshots = controllers.map((controller) => controller.snapshot);
    return {
      running: snapshots.filter((snapshot) => snapshot.phase === "running")
        .length,
      failures: snapshots.filter((snapshot) => snapshot.phase === "failed"),
    };
  }

  async remove(key: string): Promise<void> {
    const controller = this.controllers.get(key);
    if (!controller) {
      return;
    }
    await controller.stop();
    this.controllerSubscriptions.get(key)?.dispose();
    this.controllerSubscriptions.delete(key);
    this.controllers.delete(key);
  }

  async stopAll(): Promise<void> {
    const controllers = [...this.controllers.values()];
    const results = await Promise.allSettled(
      controllers.map((controller) => controller.stop()),
    );
    const failures = results.filter(
      (result): result is PromiseRejectedResult => result.status === "rejected",
    );
    if (failures.length) {
      throw new AggregateError(
        failures.map((failure) => failure.reason),
        "One or more workspace runtimes failed to stop",
      );
    }
  }
}
