import { describe, expect, it } from 'vitest';
import { jsonLiteral } from '../src/sdk/index.js';
import { assertStrictArtifactV3 } from '../src/strict.js';
import { makeStrictArtifact } from './helpers/strict-fixture.js';

describe('plugin descriptor JSON arguments', () => {
  it.each([
    ['Date', new Date('2026-01-01T00:00:00Z')],
    ['Map', new Map([['key', 'value']])],
    ['Set', new Set(['value'])],
  ])('rejects %s instead of changing its runtime meaning', (_name, value) => {
    expect(() => jsonLiteral({ option: value }, 'plugin arguments')).toThrow(/JSON|plain|object/i);
  });

  it.each([
    ['Date', new Date('2026-01-01T00:00:00Z')],
    ['Map', new Map([['key', 'value']])],
    ['Set', new Set(['value'])],
  ])('rejects %s inside generic client-surface JSON envelopes', (_name, value) => {
    const artifacts = {
      ...makeStrictArtifact(),
      client_surfaces: { example: { version: 1, option: value } },
    };
    expect(() => assertStrictArtifactV3(artifacts)).toThrow(/JSON|plain|object/i);
  });

  it('preserves plain JSON values and shared acyclic objects', () => {
    const shared = { name: 'items' };
    const value = { first: shared, second: shared, options: [null, true, 4, 'text'] };
    expect(JSON.parse(jsonLiteral(value, 'plugin arguments'))).toEqual(value);
  });
});
