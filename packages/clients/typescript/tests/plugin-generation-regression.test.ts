import { afterEach, describe, expect, it, vi } from 'vitest';
import { makeStrictArtifact } from './helpers/strict-fixture.js';

const artifact = makeStrictArtifact({
  stacks: {
    'test:Orders': {
      export_name: 'Orders', model_name: 'Orders', module: 'test', methods: {},
    },
  },
  exports: { Orders: 'test:Orders' },
  models: { 'test:Orders': { name: 'Orders', module: 'test' } },
});
const descriptor = {
  name: 'independent-example',
  generatedImport: {
    module: '@example/client-plugin',
    exportName: 'ExamplePlugin',
    arguments: [],
  },
  generation: {
    exports: ['example'],
    resultType: {
      module: '@example/client-plugin',
      exportName: 'ExampleResult',
      typeArguments: [],
    },
  },
  create: () => ({ example: true }),
};

async function generators(payload = artifact) {
  vi.doMock('../src/project-cache.js', () => ({
    loadStrictArtifactsForProjectKey: vi.fn(async () => ({
      payload,
      source: { projectKey: 'example', client: 'example', artifactPath: '/cache/projects/example/stackemic.artifacts.json', projectDirectory: '/cache/projects/example', cacheRoot: '/cache', sha256: 'fixture' },
    })),
  }));
  return import('../src/plugins/vite.js');
}

async function generateCode(plugin: typeof descriptor, payload = artifact) {
  const { stackemic } = await generators(payload);
  const vite = stackemic({ projectKey: 'example', plugins: [plugin], verbose: false });
  return (vite as any).load('/@id/virtual:stackemic') as Promise<string>;
}

afterEach(() => {
  vi.doUnmock('../src/project-cache.js');
  vi.resetModules();
});

describe('generic plugin generation boundary', () => {
  it('uses unnamed external descriptors for both runtime and declaration exports', async () => {
    const code = await generateCode(descriptor);
    const { generateDeclarationsFromArtifacts } = await generators();
    const declarations = generateDeclarationsFromArtifacts(artifact, [descriptor]);
    expect(code).toContain('export const example = stackemic.example');
    expect(declarations).toContain('ExampleResult');
    expect(declarations).toMatch(/export (?:declare )?const example\b/);
  });

  it('rejects a plugin export that replaces an authored stack alias in both outputs', async () => {
    const alias = Object.keys(artifact.exports)[0];
    expect(alias).toBeTruthy();
    const plugin = { ...descriptor, generation: { ...descriptor.generation, exports: [alias] } };
    await expect(generateCode(plugin)).rejects.toThrow(/collid|collision|reserved|duplicate/i);
    const { generateDeclarationsFromArtifacts } = await generators();
    expect(() => generateDeclarationsFromArtifacts(artifact, [plugin])).toThrow(/collid|collision|reserved|duplicate/i);
  });

  it.each(['example; globalThis.compromised = true', 'class', 'import', 'await', 'eval', 'arguments'])(
    'rejects invalid result export identifier %s before emitting code', async (name) => {
    const plugin = {
      ...descriptor,
      generation: { ...descriptor.generation, exports: [name] },
    };
    await expect(generateCode(plugin)).rejects.toThrow(/identifier|invalid|export/i);
  });

  it.each(['class', 'import', 'await', 'eval', 'arguments'])(
    'rejects reserved authored stack alias %s in both outputs', async (name) => {
      const payload = structuredClone(artifact);
      payload.exports = { [name]: 'test:Orders' };
      payload.stacks['test:Orders'].export_name = name;
      await expect(generateCode(descriptor, payload)).rejects.toThrow(/identifier|invalid|reserved|collid/i);
      const { generateDeclarationsFromArtifacts } = await generators(payload);
      expect(() => generateDeclarationsFromArtifacts(payload, [descriptor])).toThrow(/identifier|invalid|reserved|collid/i);
    },
  );

  it.each(['createStackemicClient', '__stackemicArtifacts', '__stackemicClientPlugin0'])(
    'rejects authored alias colliding with generated local binding %s', async (name) => {
      const payload = structuredClone(artifact);
      payload.exports = { [name]: 'test:Orders' };
      payload.stacks['test:Orders'].export_name = name;
      await expect(generateCode(descriptor, payload)).rejects.toThrow(/identifier|invalid|reserved|collid/i);
    },
  );

  it.each(['createStackemicClient', '__stackemicArtifacts', '__stackemicClientPlugin0'])(
    'rejects plugin export colliding with generated local binding %s', async (name) => {
      const plugin = { ...descriptor, generation: { ...descriptor.generation, exports: [name] } };
      await expect(generateCode(plugin)).rejects.toThrow(/identifier|invalid|reserved|collid/i);
    },
  );

  it('quotes module specifiers as data', async () => {
    const module = "@example/plugin'; globalThis.compromised = true; //";
    const plugin = { ...descriptor, generatedImport: { ...descriptor.generatedImport, module } };
    const code = await generateCode(plugin);
    expect(code).toContain(`from ${JSON.stringify(module)}`);
  });
});
