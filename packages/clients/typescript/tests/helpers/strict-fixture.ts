import type { StackemicClientArtifacts } from '../../src/types.js';

export function makeStrictArtifact(
  overrides: Partial<StackemicClientArtifacts> = {}
): StackemicClientArtifacts {
  const endpoints = Object.fromEntries(
    Object.entries(overrides.endpoints ?? {}).map(([endpointId, endpoint]) => [
      endpointId,
      {
        response_transport: 'json',
        stream_item_schema: null,
        ...endpoint,
      },
    ]),
  );
  const stacks = Object.fromEntries(
    Object.entries(overrides.stacks ?? {}).map(([stackId, stack]) => {
      const endpointIds = Object.values(stack.methods ?? {})
        .map((method) => method.endpoint_id)
        .filter(Boolean);
      return [
        stackId,
        {
          primary_model_id: stackId,
          model_ids: [stackId],
          constellation_ids: [],
          surface_ids: [],
          endpoint_ids: endpointIds,
          ...stack,
        },
      ];
    }),
  );
  return {
    version: 3,
    generated_at: '2026-01-01T00:00:00Z',
    application: { id: 'test-app', root: '/tmp/test-app' },
    applications: {},
    base_url: '/api',
    endpoints,
    stacks,
    exports: {},
    models: {},
    schemas: {},
    ...overrides,
    endpoints,
    stacks,
  };
}
