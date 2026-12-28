import { describe, expect, it } from 'vitest'
import { StackemicTanstack } from '@lunisticai/stackemic-tanstack'

import { generateStackemicDeclarations } from '../src/declarations.js'
import { makeStrictArtifact } from './helpers/strict-fixture.js'

describe('Stackemic declaration generation', () => {
  it('omits generation metadata from declarations', () => {
    const first = makeStrictArtifact({
      generated_at: '2026-08-24T08:00:00Z',
      etag: 'first-etag',
    } as any)
    const second = makeStrictArtifact({
      generated_at: '2026-08-24T08:01:00Z',
      etag: 'second-etag',
    } as any)

    const firstDeclaration = generateStackemicDeclarations(first)
    const secondDeclaration = generateStackemicDeclarations(second)

    expect(secondDeclaration).toBe(firstDeclaration)
    expect(firstDeclaration).not.toContain('generated_at')
    expect(firstDeclaration).not.toContain('"etag"')
    expect(firstDeclaration).not.toContain('2026-08-24T08:00:00Z')
    expect(firstDeclaration).not.toContain('first-etag')
  })

  it('emits ambient modules with endpoint ids and TanStack helpers', () => {
    const declarations = generateStackemicDeclarations(
      makeStrictArtifact({
        endpoints: {
          'DeckModel_get_tree': {
            id: 'DeckModel_get_tree',
            method: 'GET',
            path: '/api/decks/{id}/tree',
            summary: null,
            description: null,
            tags: [],
            path_params: ['id'],
            query_params: [],
            request_required: false,
            request_schema: null,
            response_schema: null,
            success_status: '200',
            options: {},
            error_contract: {},
            related_methods: [],
          },
          'DeckModel_save_tree': {
            id: 'DeckModel_save_tree',
            method: 'PUT',
            path: '/api/decks/{id}/tree',
            summary: null,
            description: null,
            tags: [],
            path_params: ['id'],
            query_params: [],
            request_required: true,
            request_schema: { type: 'object' },
            response_schema: null,
            success_status: '200',
            options: {},
            error_contract: {},
            related_methods: [],
          },
        },
        stacks: {
          'server.models:DeckModel': {
            export_name: 'DeckModel',
            model_name: 'DeckModel',
            module: 'server.models',
            methods: {
              get_tree: {
                endpoint_id: 'DeckModel_get_tree',
                http_method: 'GET',
                path: '/api/decks/{id}/tree',
                path_params: ['id'],
                query_params: [],
                has_body: false,
                success_status: '200',
                request_schema: null,
                response_schema: null,
              },
              save_tree: {
                endpoint_id: 'DeckModel_save_tree',
                http_method: 'PUT',
                path: '/api/decks/{id}/tree',
                path_params: ['id'],
                query_params: [],
                has_body: true,
                success_status: '200',
                request_schema: { type: 'object' },
                response_schema: null,
              },
            },
          },
        },
        exports: {
          DeckModel: 'server.models:DeckModel',
        },
        models: {
          'server.models:DeckModel': {
            name: 'DeckModel',
            module: 'server.models',
          },
        },
      }),
      [StackemicTanstack],
    )

    expect(declarations).toContain('declare module "stackemic"')
    expect(declarations).toContain('export type StackemicGeneratedArtifacts =')
    expect(declarations).toContain('readonly "DeckModel_get_tree": {')
    expect(declarations).toContain('readonly "path_params": readonly [')
    expect(declarations).toContain('readonly "has_body": false')
    expect(declarations).toContain('__StackemicGeneratedPluginResult0<StackemicGeneratedEndpointMap, StackemicGeneratedArtifacts["schemas"]>')
    expect(declarations).toContain('export const stackemic: StackemicGeneratedBundle')
    expect(declarations).toContain('export const apps: StackemicGeneratedBundle["apps"]')
    expect(declarations).not.toContain('export const sync')
    expect(declarations).toContain('export const DeckModel: StackemicGeneratedBundle["stacks"]["server.models:DeckModel"]')
    expect(declarations).not.toContain('export const DeckModel: any')
    expect(declarations).toContain('export const queryOptions')
    expect(declarations).toContain('declare module "virtual:stackemic"')
  })

  it('types public stack aliases from the exact strict artifact export map', () => {
    const declarations = generateStackemicDeclarations(
      makeStrictArtifact({
        endpoints: {
          'TabStack_list_tree_tabs': {
            id: 'TabStack_list_tree_tabs',
            method: 'GET',
            path: '/tabs/tree/{tree_name}',
            summary: null,
            description: null,
            tags: [],
            path_params: ['tree_name'],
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
          'app:TabSessionRecord': {
            export_name: 'TabStack',
            model_name: 'TabSessionRecord',
            module: 'app',
            methods: {},
          },
          'app:TabStack': {
            export_name: 'TabstackStack',
            model_name: 'TabStack',
            module: 'app',
            methods: {
              list_tree_tabs: {
                endpoint_id: 'TabStack_list_tree_tabs',
                http_method: 'GET',
                path: '/tabs/tree/{tree_name}',
                path_params: ['tree_name'],
                query_params: [],
                has_body: false,
                success_status: '200',
                request_schema: null,
                response_schema: null,
              },
            },
          },
        },
        exports: {
          TabStack: 'app:TabSessionRecord',
          TabstackStack: 'app:TabStack',
        },
        models: {
          'app:TabSessionRecord': {
            name: 'TabSessionRecord',
            module: 'app',
          },
          'app:TabStack': {
            name: 'TabStack',
            module: 'app',
          },
        },
      }),
    )

    expect(declarations).toContain('export const TabStack: StackemicGeneratedBundle["stacks"]["app:TabSessionRecord"]')
    expect(declarations).not.toContain('export const TabStack: StackemicGeneratedBundle["stacks"]["app:TabStack"]')
  })
})
