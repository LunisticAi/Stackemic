import { makeStrictArtifact } from './strict-fixture.js';

const revisionSchema = {
  type: 'object',
  properties: { revision: { type: 'integer' } },
  required: ['revision'],
};

export function websocketArtifacts(responseSchema: unknown = revisionSchema) {
  return makeStrictArtifact({
    base_url: 'https://example.test/api',
    endpoints: {
      'Changes.live': {
        id: 'Changes.live',
        method: 'WEBSOCKET',
        path: '/api/live/{workspace}',
        summary: null,
        description: null,
        tags: [],
        path_params: ['workspace'],
        query_params: ['filter'],
        required_query_params: [],
        request_required: false,
        request_schema: null,
        response_schema: responseSchema,
        response_transport: 'websocket',
        stream_item_schema: null,
        success_status: null,
        options: {},
        error_contract: {},
        related_methods: [],
      },
    },
    stacks: {
      'example:Changes': {
        export_name: 'ChangesStack',
        model_name: 'Changes',
        module: 'example',
        methods: {
          live_changes: {
            endpoint_id: 'Changes.live',
            http_method: 'WEBSOCKET',
            path: '/api/live/{workspace}',
            path_params: ['workspace'],
            query_params: ['filter'],
            has_body: false,
          },
        },
      },
    },
    models: { 'example:Changes': { name: 'Changes', module: 'example' } },
    exports: { ChangesStack: 'example:Changes' },
  } as any);
}
