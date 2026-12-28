import { describe, expect, it } from 'vitest';

import { assertStrictArtifactV3 } from '../../src/strict.js';
import { makeStrictArtifact } from '../helpers/strict-fixture.js';

describe('strict artifact validation', () => {
  it('requires related_methods to be objects', () => {
    const artifacts = makeStrictArtifact({
      endpoints: {
        'Task.list': {
          id: 'Task.list',
          method: 'GET',
          path: '/tasks',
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
          related_methods: ['invalid' as unknown as Record<string, unknown>],
        },
      },
      stacks: {},
    });
    expect(() => assertStrictArtifactV3(artifacts)).toThrow(
      'Endpoint related method is invalid: Task.list[0]'
    );
  });
});
