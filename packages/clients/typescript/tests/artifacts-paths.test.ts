import { beforeEach, describe, expect, it } from 'vitest';
import fs from 'node:fs/promises';
import os from 'node:os';
import path from 'node:path';

import { loadArtifactJson } from '../src/cache.js';
import { loadArtifactsForProjectKey } from '../src/project-cache.js';
import { sync } from '../src/sync.js';
import type { CacheMeta, CachedProject } from '../src/node-types.js';
import { makeStrictArtifact } from './helpers/strict-fixture.js';

async function writeJson(file: string, obj: unknown) {
  await fs.mkdir(path.dirname(file), { recursive: true });
  await fs.writeFile(file, JSON.stringify(obj, null, 2));
}

describe('canonical artifact paths', () => {
  let tmp: string;
  let projDir: string;

  beforeEach(async () => {
    tmp = await fs.mkdtemp(path.join(os.tmpdir(), 'stackemic-cache-'));
    process.env.STACKEMIC_CACHE_DIR = tmp;
    projDir = path.join(tmp, 'projects', 'demo');
    await fs.mkdir(projDir, { recursive: true });
  });

  it('loadArtifactJson reads the canonical path field', async () => {
    const strictPath = path.join(projDir, 'stackemic.artifacts.json');
    await writeJson(strictPath, {
      version: 3,
      generated_at: '2026-01-01T00:00:00Z',
      application: { id: 'test-app', root: '/tmp/test-app' },
      base_url: '/api',
      endpoints: {
        'Ping.ping': {
          id: 'Ping.ping',
          method: 'GET',
          path: '/ping',
          summary: null,
          description: null,
          tags: [],
          path_params: [],
          query_params: [],
          request_required: false,
          request_schema: null,
          response_schema: null,
          response_transport: 'json',
          stream_item_schema: null,
          success_status: '200',
          options: {},
          error_contract: {},
          related_methods: [],
        },
      },
      stacks: {
        'demo:Ping': {
          export_name: 'Ping',
          model_name: 'Ping',
          module: 'demo',
          primary_model_id: 'demo:Ping',
          model_ids: ['demo:Ping'],
          constellation_ids: [],
          surface_ids: [],
          endpoint_ids: ['Ping.ping'],
          methods: {
            ping: {
              endpoint_id: 'Ping.ping',
              http_method: 'GET',
              path: '/ping',
              path_params: [],
              query_params: [],
              has_body: false,
            },
          },
        },
      },
      exports: {
        Ping: 'demo:Ping',
      },
      models: {
        'demo:Ping': {
          module: 'demo',
          name: 'Ping',
        },
      },
      schemas: {},
    });

    const meta: CacheMeta = {
      project_root: tmp,
      updated_at: '2025-01-01T00:00:00Z',
      artifacts: {
        clients: {
          path: strictPath,
          type: 'json',
          written_at: '2025-01-01T00:00:00Z',
        },
      },
    };
    await writeJson(path.join(projDir, 'meta.json'), meta);

    const project: CachedProject = { directory: projDir, meta };
    const artifacts = await loadArtifactJson(project, 'clients');
    expect(artifacts).not.toBeNull();
    expect(artifacts?.version).toBe(3);
  });

  it('sync skips rewriting unchanged strict artifacts', async () => {
    const sourcePath = path.join(tmp, 'input', 'stackemic.artifacts.json');
    const outDir = path.join(tmp, 'generated');
    await writeJson(
      sourcePath,
      makeStrictArtifact({
        endpoints: {
          'Ping.ping': {
            id: 'Ping.ping',
            method: 'GET',
            path: '/ping',
            summary: null,
            description: null,
            tags: [],
            path_params: [],
            query_params: [],
            request_required: false,
            request_schema: null,
            response_schema: null,
            success_status: '200',
            options: {},
            error_contract: {},
            related_methods: [],
          },
        },
        stacks: {
          'demo:Ping': {
            export_name: 'Ping',
            model_name: 'Ping',
            module: 'demo',
            primary_model_id: 'demo:Ping',
            model_ids: ['demo:Ping'],
            constellation_ids: [],
            surface_ids: [],
            endpoint_ids: ['Ping.ping'],
            methods: {
              ping: {
                endpoint_id: 'Ping.ping',
                http_method: 'GET',
                path: '/ping',
                path_params: [],
                query_params: [],
                has_body: false,
              },
            },
          },
        },
        exports: {
          Ping: 'demo:Ping',
        },
        models: {
          'demo:Ping': {
            module: 'demo',
            name: 'Ping',
          },
        },
      }),
    );

    const { changed: firstChanged } = await sync({ artifactsFile: sourcePath, outDir });
    const outputPath = path.join(outDir, 'stackemic.artifacts.json');
    const firstStat = await fs.stat(outputPath);

    await new Promise((resolve) => setTimeout(resolve, 20));

    const { changed: secondChanged } = await sync({ artifactsFile: sourcePath, outDir });
    const secondStat = await fs.stat(outputPath);

    expect(firstChanged).toBe(true);
    expect(secondChanged).toBe(false);
    expect(secondStat.mtimeMs).toBe(firstStat.mtimeMs);
  });

  it('does not load a cache project that has no clients index', async () => {
    const projectDir = path.join(tmp, 'projects', 'no-index-demo');
    const artifactPath = path.join(projectDir, 'stackemic.artifacts.json');
    await writeJson(artifactPath, makeStrictArtifact({ base_url: '/no-index-api' }));

    await expect(loadArtifactsForProjectKey('no-index-demo')).resolves.toBeNull();
  });
});
