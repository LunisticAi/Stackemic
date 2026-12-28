export interface TrustSubscription {
  dispose(): void;
}

export class WorkspaceTrustController {
  private subscription: TrustSubscription | null = null;
  private startPromise: Promise<void> | null = null;
  private started = false;
  private stopped = false;

  constructor(
    private readonly isTrusted: () => boolean,
    private readonly onDidGrantTrust: (listener: () => void) => TrustSubscription,
    private readonly start: () => Promise<void>,
    private readonly stop: () => Promise<void>,
    private readonly onStartError: (error: unknown) => void,
  ) {}

  activate(): void {
    this.subscription = this.onDidGrantTrust(() => this.ensureStarted());
    if (this.isTrusted()) {
      this.ensureStarted();
    }
  }

  async deactivate(): Promise<void> {
    this.stopped = true;
    this.subscription?.dispose();
    this.subscription = null;
    await this.startPromise;
    if (this.started) {
      await this.stop();
      this.started = false;
    }
  }

  private ensureStarted(): void {
    if (this.stopped || this.startPromise) {
      return;
    }
    this.startPromise = this.start()
      .then(() => {
        this.started = true;
      })
      .catch((error: unknown) => {
        this.onStartError(error);
        this.startPromise = null;
      });
  }
}
