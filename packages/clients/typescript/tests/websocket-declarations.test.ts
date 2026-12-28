import fs from 'node:fs/promises';
import os from 'node:os';
import path from 'node:path';
import ts from 'typescript';
import { expect, it } from 'vitest';
import { generateStackemicDeclarations } from '../src/declarations.js';
import { websocketArtifacts } from './helpers/websocket-artifact.js';

it('compiles generated socket methods with required inputs, inferred messages, and synchronous disposal', async () => {
  const root = await fs.mkdtemp(path.join(os.tmpdir(), 'stackemic-ws-types-'));
  try {
    const artifacts = websocketArtifacts();
    (artifacts.endpoints as any)['Changes.all'] = {
      ...artifacts.endpoints['Changes.live'],
      id: 'Changes.all',
      path: '/api/all',
      path_params: [],
    };
    (artifacts.stacks['example:Changes'].methods as any).all = {
      ...artifacts.stacks['example:Changes'].methods.live_changes,
      endpoint_id: 'Changes.all',
      path: '/api/all',
      path_params: [],
    };
    (artifacts.stacks['example:Changes'].endpoint_ids as string[]).push(
      'Changes.all'
    );
    const declarations = path.join(root, 'generated.d.ts');
    const consumer = path.join(root, 'consumer.ts');
    await fs.writeFile(declarations, generateStackemicDeclarations(artifacts));
    await fs.writeFile(
      consumer,
      `
import { ChangesStack, createStackemic } from 'virtual:stackemic';
import type { StackemicSubscription, StackemicConnectionState } from '@lunisticai/stackemic/browser';
const subscription: StackemicSubscription = ChangesStack.live_changes({ workspace: 'one' }, {
  onMessage(change) {
    const revision: number = change.revision;
    // @ts-expect-error revision is a number
    const wrong: string = change.revision;
  },
  onReady(event) { const reconnected: boolean = event.reconnected; },
  onStateChange(state) { const typed: StackemicConnectionState = state; },
});
subscription.dispose();
ChangesStack.all().dispose();
const url: string = ChangesStack.all.url();
// @ts-expect-error required path input remains required for URL generation
ChangesStack.live_changes.url();
// @ts-expect-error missing required endpoint input
ChangesStack.live_changes();
// @ts-expect-error missing workspace
ChangesStack.live_changes({});
// @ts-expect-error HTTP headers are not subscription options
ChangesStack.live_changes({ workspace: 'one' }, { headers: {} });
createStackemic({ websocket: { getToken: async () => 'token' } }).ChangesStack.live_changes({ workspace: 'one' });
`
    );
    const program = ts.createProgram({
      rootNames: [declarations, consumer],
      options: {
        strict: true,
        noEmit: true,
        skipLibCheck: false,
        target: ts.ScriptTarget.ES2020,
        module: ts.ModuleKind.ESNext,
        moduleResolution: ts.ModuleResolutionKind.Bundler,
        ignoreDeprecations: '6.0',
        baseUrl: path.resolve(__dirname, '..'),
        paths: { '@lunisticai/stackemic/browser': ['./dist/browser.d.ts'] },
        lib: ['lib.es2020.d.ts', 'lib.dom.d.ts', 'lib.dom.iterable.d.ts'],
        types: [],
      },
    });
    expect(
      ts
        .getPreEmitDiagnostics(program)
        .map((d) => ts.flattenDiagnosticMessageText(d.messageText, '\n'))
    ).toEqual([]);
  } finally {
    await fs.rm(root, { recursive: true, force: true });
  }
}, 30_000);
