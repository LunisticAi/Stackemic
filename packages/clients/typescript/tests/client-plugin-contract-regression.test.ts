import { describe, expect, it, vi } from 'vitest';

import { createStackemicClient } from '../src/bundle.js';
import { makeStrictArtifact } from './helpers/strict-fixture.js';

describe('configured client plugin contract', () => {
  it('rejects duplicate plugin names before either plugin creates side effects', () => {
    const first = vi.fn(() => ({ first: true }));
    const second = vi.fn(() => ({ second: true }));

    expect(() =>
      createStackemicClient(makeStrictArtifact(), {
        plugins: [
          { name: 'duplicate', create: first },
          { name: 'duplicate', create: second },
        ],
      })
    ).toThrow(/duplicate/i);
    expect(first).not.toHaveBeenCalled();
    expect(second).not.toHaveBeenCalled();
  });

  it('validates every configured artifact before any plugin is created', () => {
    const calls: string[] = [];
    const first = {
      name: 'first',
      validateArtifacts: () => {
        calls.push('validate first');
      },
      create: () => {
        calls.push('create first');
        return { first: true };
      },
    };
    const second = {
      name: 'second',
      validateArtifacts: () => {
        calls.push('validate second');
        throw new Error('second surface is invalid');
      },
      create: () => {
        calls.push('create second');
        return { second: true };
      },
    };

    expect(() =>
      createStackemicClient(makeStrictArtifact(), {
        plugins: [first, second],
      })
    ).toThrow('second surface is invalid');
    expect(calls).toEqual(['validate first', 'validate second']);
  });

  it.each(['client', 'stackemic', 'createStackemic'])(
    'rejects declared core export %s before plugin creation', (name) => {
    const create = vi.fn(() => ({ [name]: 'replacement' }));
    const plugin = {
      name: 'core-collision',
      generation: {
        exports: [name],
        resultType: {
          module: '@example/plugin',
          exportName: 'Result',
          typeArguments: [],
        },
      },
      create,
    };

    expect(() =>
      createStackemicClient(makeStrictArtifact(), {
        plugins: [plugin],
      })
    ).toThrow(/client|reserved|collision|collid/i);
    expect(create).not.toHaveBeenCalled();
  });

  it('rejects overlapping declared exports before either plugin is created', () => {
    const first = vi.fn(() => undefined);
    const second = vi.fn(() => undefined);
    const generation = {
      exports: ['shared'],
      resultType: {
        module: '@example/plugin',
        exportName: 'Result',
        typeArguments: [],
      },
    };

    expect(() => createStackemicClient(makeStrictArtifact(), {
      plugins: [
        { name: 'first', generation, create: first },
        { name: 'second', generation, create: second },
      ],
    })).toThrow(/shared|duplicate|collision|collid/i);
    expect(first).not.toHaveBeenCalled();
    expect(second).not.toHaveBeenCalled();
  });

  it('rejects overlapping runtime plugin results instead of last-writer wins', () => {
    expect(() =>
      createStackemicClient(makeStrictArtifact(), {
        plugins: [
          { name: 'first', create: () => ({ shared: 'first' }) },
          { name: 'second', create: () => ({ shared: 'second' }) },
        ],
      })
    ).toThrow(/shared|duplicate|collision/i);
  });

  it('rejects undeclared runtime results that replace core members', () => {
    expect(() =>
      createStackemicClient(makeStrictArtifact(), {
        plugins: [
          { name: 'unsafe-result', create: () => ({ apps: 'replacement' }) },
        ],
      })
    ).toThrow(/apps|reserved|collision/i);
  });

  it('preserves explicit creation order and independent result values', () => {
    const calls: string[] = [];
    const bundle = createStackemicClient(makeStrictArtifact(), {
      plugins: [
        {
          name: 'first',
          create: () => {
            calls.push('first');
            return { first: 1 };
          },
        },
        {
          name: 'second',
          create: () => {
            calls.push('second');
            return { second: 2 };
          },
        },
      ],
    });

    expect(calls).toEqual(['first', 'second']);
    expect(bundle.first).toBe(1);
    expect(bundle.second).toBe(2);
    expect(typeof bundle.client.request).toBe('function');
  });
});
