import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import { pathToFileURL } from 'node:url';
import { describe, expect, it } from 'vitest';
import { build } from 'vite';

import { stackemic as stackemicVite } from '../src/plugins/vite.js';
import { makeStrictArtifact } from './helpers/strict-fixture.js';
import { CLIENTS_META_ARTIFACTS, writeClientsIndex } from './helpers/clients-index.js';

const DIST_DIR = path.resolve(__dirname, '../dist');
const UNSAFE_TOKENS = [
  'env-paths',
  'chokidar',
  '@tanstack/react-query',
  '.homedir(',
  'node:fs',
  'node:path',
  'node:os',
  'process.env',
  'fs/promises',
  'from "os"',
  "from 'os'",
];

function staticImports(source: string): string[] {
  const imports = new Set<string>();
  const patterns = [
    /import\s+(?:[^'"]+\s+from\s+)?["']([^"']+)["']/g,
    /export\s+[^'"]+\s+from\s+["']([^"']+)["']/g,
  ];
  for (const pattern of patterns) {
    let match: RegExpExecArray | null;
    while ((match = pattern.exec(source)) !== null) {
      imports.add(match[1]);
    }
  }
  return Array.from(imports);
}

function moduleImports(source: string): string[] {
  const imports = new Set(staticImports(source));
  const dynamic = /import\s*\(\s*["']([^"']+)["']\s*\)/g;
  let match: RegExpExecArray | null;
  while ((match = dynamic.exec(source)) !== null) imports.add(match[1]);
  return Array.from(imports);
}

function collectBrowserFiles(entry: string): string[] {
  const seen = new Set<string>();
  const queue = [entry];

  while (queue.length) {
    const file = queue.shift()!;
    if (seen.has(file)) continue;
    seen.add(file);

    const source = fs.readFileSync(file, 'utf8');
    for (const specifier of moduleImports(source)) {
      if (!specifier.startsWith('.')) continue;
      const resolved = path.resolve(path.dirname(file), specifier);
      queue.push(resolved.endsWith('.js') ? resolved : `${resolved}.js`);
    }
  }

  return Array.from(seen);
}

function downstreamArtifact() {
  const modelId = 'demo:Health';
  return makeStrictArtifact({
    endpoints: {
      'Health.check': {
        id: 'Health.check',
        method: 'GET',
        path: '/health',
        summary: null,
        description: null,
        tags: [],
        path_params: [],
        query_params: [],
        request_required: false,
        request_schema: null,
        response_schema: {
          type: 'object',
          properties: { ok: { type: 'boolean' } },
          required: ['ok'],
          additionalProperties: false,
        },
        response_transport: 'json',
        stream_item_schema: null,
        success_status: '200',
        options: { stream: false },
        error_contract: {},
        related_methods: [],
      },
    },
    stacks: {
      [modelId]: {
        export_name: 'HealthStack',
        model_name: 'Health',
        module: 'demo',
        primary_model_id: modelId,
        model_ids: [modelId],
        constellation_ids: [],
        surface_ids: [],
        endpoint_ids: ['Health.check'],
        methods: {
          check: {
            endpoint_id: 'Health.check',
            http_method: 'GET',
            path: '/health',
            path_params: [],
            query_params: [],
            has_body: false,
          },
        },
      },
    },
    exports: { HealthStack: modelId },
    models: { [modelId]: { module: 'demo', name: 'Health' } },
  });
}

describe('browser entrypoint', () => {
  it('keeps the complete browser import graph free of Node-only code', () => {
    const files = collectBrowserFiles(path.join(DIST_DIR, 'browser.js'));
    const merged = files.map((file) => fs.readFileSync(file, 'utf8')).join('\n');

    for (const token of UNSAFE_TOKENS) {
      expect(merged, `browser static graph contains ${token}`).not.toContain(token);
    }
    expect(merged).not.toMatch(/import\s*\([^)]*sync/);
  });

  it('keeps browser declarations free of Node and Vite dependencies', () => {
    const declarations = fs.readFileSync(path.join(DIST_DIR, 'browser.d.ts'), 'utf8');
    for (const token of [...UNSAFE_TOKENS, "from 'vite'", 'from "vite"']) {
      expect(declarations, `browser declarations contain ${token}`).not.toContain(token);
    }
    for (const nodeOnlyType of [
      'SyncOptions',
      'CacheArtifactMeta',
      'CacheMeta',
      'CachedProject',
    ]) {
      expect(declarations).not.toContain(nodeOnlyType);
    }
  });

  it('publishes only explicit browser, node, peer, push, SDK, Vite, and WebAssembly subpaths', () => {
    const packageJson = JSON.parse(
      fs.readFileSync(path.resolve(__dirname, '../package.json'), 'utf8'),
    );

    expect(packageJson.main).toBeUndefined();
    expect(packageJson.types).toBeUndefined();
    expect(packageJson.exports['.']).toBeUndefined();
    expect(Object.keys(packageJson.exports).sort()).toEqual([
      './browser',
      './node',
      './peer',
      './peer-browser',
      './peer-node',
      './push',
      './sdk',
      './vite',
      './wasm',
      './wasm/iroh_wasm_bg.wasm',
    ]);
    expect(fs.existsSync(path.join(DIST_DIR, 'index.js'))).toBe(false);
  });

  it('builds and executes a downstream Vite client without Node chunks', async () => {
    const fixtureRoot = fs.mkdtempSync(
      path.join(os.tmpdir(), 'stackemic-vite-consumer-'),
    );
    const cacheRoot = path.join(fixtureRoot, 'cache');
    const projectDir = path.join(cacheRoot, 'projects', 'demo');
    const outDir = path.join(fixtureRoot, 'dist');
    const artifactsPath = path.join(projectDir, 'stackemic.artifacts.json');
    fs.mkdirSync(projectDir, { recursive: true });
    fs.writeFileSync(
      artifactsPath,
      JSON.stringify(downstreamArtifact()),
      'utf8',
    );
    await writeClientsIndex(projectDir);
    fs.writeFileSync(
      path.join(projectDir, 'meta.json'),
      JSON.stringify({
        project_key: 'demo',
        updated_at: '2026-07-19T00:00:00Z',
        artifacts: CLIENTS_META_ARTIFACTS,
      }),
      'utf8',
    );
    fs.writeFileSync(
      path.join(fixtureRoot, 'entry.ts'),
      'export { createStackemic } from "virtual:stackemic";\n',
      'utf8',
    );

    const previousCacheRoot = process.env.STACKEMIC_CACHE_DIR;
    const previousWindow = (globalThis as { window?: unknown }).window;
    const warnings: string[] = [];
    process.env.STACKEMIC_CACHE_DIR = cacheRoot;
    try {
      await build({
        root: fixtureRoot,
        logLevel: 'silent',
        plugins: [
          stackemicVite({
            projectKey: 'demo',
            startupMaxWaitMs: 0,
            verbose: false,
          }),
        ],
        resolve: {
          alias: {
            '@lunisticai/stackemic/browser': path.join(
              DIST_DIR,
              'browser.js',
            ),
          },
        },
        build: {
          outDir,
          emptyOutDir: true,
          lib: {
            entry: path.join(fixtureRoot, 'entry.ts'),
            formats: ['es'],
            fileName: 'consumer',
          },
          rollupOptions: {
            onwarn(warning) {
              warnings.push(warning.message);
            },
          },
        },
      });

      const chunks = fs
        .readdirSync(outDir, { recursive: true })
        .map(String)
        .filter((file) => /\.(?:m?js)$/.test(file))
        .map((file) => path.join(outDir, file));
      expect(chunks.length).toBeGreaterThan(0);
      const emitted = chunks
        .map((file) => fs.readFileSync(file, 'utf8'))
        .join('\n');
      for (const token of UNSAFE_TOKENS) {
        expect(emitted, `downstream chunk contains ${token}`).not.toContain(
          token,
        );
      }
      expect(emitted).not.toMatch(/import\s*\([^)]*sync/);
      expect(
        warnings.filter((warning) =>
          /externalized for browser compatibility|node built-in/i.test(
            warning,
          ),
        ),
      ).toEqual([]);

      (globalThis as { window?: unknown }).window = {
        location: { origin: 'https://consumer.test' },
      };
      const generated = await import(
        `${pathToFileURL(chunks[0]).href}?${
          Date.now()
        }`
      );
      const requests: Array<{ url: string; init: RequestInit }> = [];
      let attempts = 0;
      const beforeRequest = ({ init }: { init?: RequestInit }) => ({
        ...init,
        headers: {
          ...(init?.headers as Record<string, string> | undefined),
          'X-Interceptor': 'yes',
        },
      });
      const configured = generated.createStackemic({
        baseUrl: 'http://api.example.test',
        defaultHeaders: { Authorization: 'Bearer token' },
        fetchImpl: (async (input: string | URL, init?: RequestInit) => {
          attempts += 1;
          requests.push({ url: String(input), init: init ?? {} });
          if (attempts === 1) return new Response('retry', { status: 503 });
          return new Response(JSON.stringify({ ok: true }), {
            headers: { 'content-type': 'application/json' },
          });
        }) as typeof fetch,
        timeoutMs: 1_000,
        allowInsecureHttp: true,
        allowBodyOnGet: true,
        interceptors: { beforeRequest },
        retry: {
          attempts: 2,
          statuses: [503],
          baseDelayMs: 0,
          maxDelayMs: 0,
        },
      });

      await expect(configured.HealthStack.check()).resolves.toEqual({
        ok: true,
      });
      expect(attempts).toBe(2);
      expect(requests[1].url).toBe('http://api.example.test/health');
      expect(requests[1].init.headers).toMatchObject({
        Authorization: 'Bearer token',
        'X-Interceptor': 'yes',
      });
      await configured.client.request('Health.check', {
        body: { probe: true },
      } as never);
      expect(requests[2].init.body).toBe(JSON.stringify({ probe: true }));

      const timed = generated.createStackemic({
        baseUrl: 'http://api.example.test',
        allowInsecureHttp: true,
        timeoutMs: 1,
        fetchImpl: (async (_input: string | URL, init?: RequestInit) =>
          new Promise<Response>((_resolve, reject) => {
            init?.signal?.addEventListener(
              'abort',
              () =>
                reject(
                  new DOMException('aborted', 'AbortError'),
                ),
              { once: true },
            );
          })) as typeof fetch,
      });
      await expect(timed.HealthStack.check()).rejects.toThrow(/aborted/i);
    } finally {
      if (previousCacheRoot === undefined) {
        delete process.env.STACKEMIC_CACHE_DIR;
      } else {
        process.env.STACKEMIC_CACHE_DIR = previousCacheRoot;
      }
      if (previousWindow === undefined) {
        delete (globalThis as { window?: unknown }).window;
      } else {
        (globalThis as { window?: unknown }).window = previousWindow;
      }
    }
  });
});
