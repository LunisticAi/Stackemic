import { spawn, type ChildProcessWithoutNullStreams } from 'node:child_process';
import { resolve } from 'node:path';
import { createInterface } from 'node:readline';

const ROOT = resolve(__dirname, '../../../../..');
const SCRIPT = 'packages/clients/typescript/tests/peer/fixtures/full_member.py';

type Answer = Record<string, unknown>;

/** The Python admin and full member of `fixtures/full_member.py`, driven by JSON lines. */
export class PythonMember {
  private readonly waiting: ((answer: Answer) => void)[] = [];
  private readonly queue: Answer[] = [];
  private readonly errors: string[] = [];

  private constructor(private readonly child: ChildProcessWithoutNullStreams) {
    createInterface({ input: child.stdout }).on('line', (line) => {
      const value = JSON.parse(line) as Answer;
      const next = this.waiting.shift();
      if (next) next(value);
      else this.queue.push(value);
    });
    child.stderr.on('data', (chunk: Buffer) =>
      this.errors.push(chunk.toString())
    );
  }

  /**
   * Start the fixture. `STACKEMIC_PEER_PYTHON` names the interpreter command (split on spaces);
   * without it the fixture runs through `uv run python`.
   */
  static async start(
    options: {
      relay?: string;
      push?: boolean;
      lightStreamBudget?: number;
      tunnelTarget?: string;
    } = {}
  ): Promise<PythonMember> {
    const [command, ...prefix] = process.env.STACKEMIC_PEER_PYTHON
      ? process.env.STACKEMIC_PEER_PYTHON.split(' ')
      : ['uv', 'run', 'python'];
    const args = [
      ...prefix,
      SCRIPT,
      ...(options.relay ? ['--relay', options.relay] : []),
      ...(options.push ? ['--push'] : []),
      ...(options.lightStreamBudget
        ? ['--light-stream-budget', String(options.lightStreamBudget)]
        : []),
      ...(options.tunnelTarget
        ? ['--tunnel-target', options.tunnelTarget]
        : []),
    ];
    const child = spawn(command, args, { cwd: ROOT, stdio: 'pipe' });
    const member = new PythonMember(child);
    const ready = await member.read(120_000);
    if (ready.ready !== true) {
      throw new Error(`fixture did not start: ${member.errors.join('')}`);
    }
    return member;
  }

  /** What the fixture wrote on stderr. */
  get log(): string {
    return this.errors.join('');
  }

  private read(timeoutMs = 30_000): Promise<Answer> {
    const queued = this.queue.shift();
    if (queued) return Promise.resolve(queued);
    return new Promise((resolveAnswer, reject) => {
      const timer = setTimeout(
        () =>
          reject(new Error(`fixture gave no answer: ${this.errors.join('')}`)),
        timeoutMs
      );
      this.waiting.push((value) => {
        clearTimeout(timer);
        resolveAnswer(value);
      });
      this.child.once('exit', () => {
        clearTimeout(timer);
        reject(new Error(`fixture exited: ${this.errors.join('')}`));
      });
    });
  }

  async send(command: Answer): Promise<Answer> {
    this.child.stdin.write(`${JSON.stringify(command)}\n`);
    const value = await this.read();
    if (typeof value.error === 'string') throw new Error(value.error);
    return value;
  }

  async invite(
    roles: string[] = ['device'],
    labels: string[] = [],
    ttlSeconds?: number
  ): Promise<string> {
    const command = { op: 'invite', roles, labels, ttl_seconds: ttlSeconds };
    return (await this.send(command)).ticket as string;
  }

  async lightSessions(node: 'admin' | 'b'): Promise<
    {
      nodeId: string;
      labels: string[];
      path: string | null;
      connectedAt: number;
      lastSeenAt: number;
    }[]
  > {
    const value = await this.send({ op: 'light_sessions', node });
    return (value.sessions as Record<string, unknown>[]).map((item) => ({
      nodeId: item.node_id as string,
      labels: item.labels as string[],
      path: item.path as string | null,
      connectedAt: item.connected_at as number,
      lastSeenAt: item.last_seen_at as number,
    }));
  }

  async lightMembers(): Promise<
    { nodeId: string; labels: string[]; revoked: boolean }[]
  > {
    const value = await this.send({ op: 'light_members' });
    return (value.members as Record<string, unknown>[]).map((item) => ({
      nodeId: item.node_id as string,
      labels: item.labels as string[],
      revoked: item.revoked as boolean,
    }));
  }

  async pushSend(
    node: 'admin' | 'b',
    targets: string[]
  ): Promise<{
    enqueued: string[];
    skipped: { node_id: string; reason: string }[];
  }> {
    return (await this.send({ op: 'push_send', node, targets })) as never;
  }

  async isRevoked(node: 'admin' | 'b', nodeId: string): Promise<boolean> {
    return (await this.send({ op: 'is_revoked', node, node_id: nodeId }))
      .revoked as boolean;
  }

  async pushRequests(): Promise<number> {
    return (await this.send({ op: 'push_requests' })).count as number;
  }

  async pushRegistration(
    node: 'admin' | 'b',
    nodeId: string
  ): Promise<boolean> {
    return (
      await this.send({ op: 'push_registration', node, node_id: nodeId })
    ).present as boolean;
  }

  async address(
    node: 'admin' | 'b'
  ): Promise<{ nodeId: string; address: Record<string, unknown> }> {
    const value = await this.send({ op: 'address', node });
    return {
      nodeId: value.node_id as string,
      address: value.address as Record<string, unknown>,
    };
  }

  async routes(): Promise<{
    call: string;
    bytes: string;
    hold: string;
    socket: string;
    pump: string;
    tunnel: string;
    push_register: string | null;
  }> {
    return (await this.send({ op: 'routes' })) as never;
  }

  async revoke(nodeId: string): Promise<number> {
    return (await this.send({ op: 'revoke', node_id: nodeId }))
      .revoked_at as number;
  }

  /** Change the roles of a member, as `stackemic network grant` does. */
  async grant(nodeId: string, roles: string[]): Promise<void> {
    await this.send({ op: 'grant', node_id: nodeId, roles });
  }

  async revokeB(): Promise<string> {
    return (await this.send({ op: 'revoke_b' })).node_id as string;
  }

  async stop(): Promise<void> {
    try {
      await this.send({ op: 'stop' });
    } catch {
      // The fixture may exit before it answers.
    }
    await new Promise<void>((done) => {
      if (this.child.exitCode !== null) return done();
      this.child.once('exit', () => done());
      setTimeout(() => {
        this.child.kill();
        done();
      }, 10_000);
    });
  }
}
