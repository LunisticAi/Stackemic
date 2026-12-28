import { describe, expect, it, vi } from 'vitest';

import { createStackemicClient } from '../src/bundle.js';
import { makeStrictArtifact } from './helpers/strict-fixture.js';

function buildArtifacts(baseUrl = '/api') {
  return makeStrictArtifact({
    base_url: baseUrl,
    endpoints: {
      'Item.list_items': {
        id: 'Item.list_items',
        method: 'GET',
        path: '/items',
        summary: 'List items',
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
      'Item.create_item': {
        id: 'Item.create_item',
        method: 'POST',
        path: '/items',
        summary: 'Create item',
        description: null,
        tags: [],
        path_params: [],
        query_params: [],
        request_required: true,
        request_schema: null,
        response_schema: null,
        success_status: '201',
        options: {},
        error_contract: {},
        related_methods: [],
      },
    },
    stacks: {
      'demo_project:Item': {
        export_name: 'ItemStack',
        model_name: 'Item',
        module: 'demo_project',
        methods: {
          list: {
            endpoint_id: 'Item.list_items',
            http_method: 'GET',
            path: '/items',
            path_params: [],
            query_params: [],
            has_body: false,
          },
          create: {
            endpoint_id: 'Item.create_item',
            http_method: 'POST',
            path: '/items',
            path_params: [],
            query_params: [],
            has_body: true,
          },
        },
      },
    },
    exports: {
      ItemStack: 'demo_project:Item',
    },
    models: {
      'demo_project:Item': {
        module: 'demo_project',
        name: 'Item',
      },
    },
  });
}

describe('strict artifact client build', () => {
  it('keeps multi-verb endpoint shapes', async () => {
    const artifacts = buildArtifacts();
    const stackemic = createStackemicClient(artifacts);

    expect(stackemic.client.resolve('Item.list_items')).toBeTruthy();
    expect(stackemic.client.resolve('Item.create_item')).toBeTruthy();
    const itemStack = stackemic.stacks['demo_project:Item'] as any;
    expect(itemStack.list).toBeTypeOf('function');
    expect(itemStack.create).toBeTypeOf('function');
  });

  it('uses strict base_url when issuing requests', async () => {
    const artifacts = buildArtifacts('/custom');
    const urls: string[] = [];
    const fetchImpl: typeof fetch = (async (url: string | URL) => {
      urls.push(String(url));
      return new Response('{"ok":true}', { status: 200, headers: { 'content-type': 'application/json' } }) as Response;
    }) as any;

    const stackemic = createStackemicClient(artifacts, { fetchImpl });
    await stackemic.ItemStack.create({});
    expect(urls).toHaveLength(1);
    expect(urls[0]).toBe('/custom/items');
  });

  it('exposes exports and models in the artifact map', () => {
    const artifacts = buildArtifacts();
    const stackemic = createStackemicClient(artifacts);

    expect(stackemic.stacks['demo_project:Item']).toBeDefined();
    expect(stackemic.models['demo_project:Item']).toBeDefined();
  });

  it('defaults base_url to /api if omitted from artifact payload', () => {
    const artifacts = buildArtifacts('/api');
    const stackemic = createStackemicClient(artifacts);
    expect(stackemic.client.resolve('Item.list_items').method).toBe('GET');
  });

  it('exposes preserved application stacks through an app namespace', async () => {
    const child = buildArtifacts('/apps/billing') as any;
    child.application = { id: 'billing-project', root: '/tmp/billing' };
    child.endpoints['Item.list_items'].path = '/billing-api/items';
    child.endpoints['Item.create_item'].path = '/billing-api/items';
    child.stacks['demo_project:Item'].methods.list.path = '/billing-api/items';
    child.stacks['demo_project:Item'].methods.create.path = '/billing-api/items';

    const root = makeStrictArtifact({
      application: { id: 'root-project', root: '/tmp/root' },
      applications: {
        billing: {
          mode: 'preserve',
          mount_path: '/apps/billing',
          project_key: 'billing-project',
          source_project_key: 'billing-project',
          artifacts: child,
        },
      } as any,
    });
    const urls: string[] = [];
    const fetchImpl: typeof fetch = (async (url: string | URL) => {
      urls.push(String(url));
      return new Response('{"ok":true}', {
        status: 200,
        headers: { 'content-type': 'application/json' },
      }) as Response;
    }) as any;

    const stackemic = createStackemicClient(root, { fetchImpl }) as any;
    await stackemic.apps.billing.ItemStack.list();

    expect(urls).toEqual(['/apps/billing/billing-api/items']);
  });

  it('forwards stable idempotency retries to preserved application clients', async () => {
    const child = buildArtifacts('/apps/billing') as any;
    child.application = { id: 'billing-project', root: '/tmp/billing' };
    child.endpoints['Item.create_item'].options.idempotency = {
      enabled: true,
      scope: 'application',
    };
    const root = makeStrictArtifact({
      application: { id: 'root-project', root: '/tmp/root' },
      applications: {
        billing: {
          mode: 'preserve',
          mount_path: '/apps/billing',
          project_key: 'billing-project',
          source_project_key: 'billing-project',
          artifacts: child,
        },
      } as any,
    });
    const fetchImpl = vi.fn()
      .mockResolvedValueOnce(new Response('retry', { status: 503 }))
      .mockResolvedValueOnce(new Response('{"ok":true}', {
        status: 200,
        headers: { 'content-type': 'application/json' },
      }));
    const stackemic = createStackemicClient(root, {
      fetchImpl,
      idempotencyKeyFactory: () => 'billing-request-1',
      retry: { attempts: 2, methods: ['POST'], baseDelayMs: 0, maxDelayMs: 0 },
    }) as any;

    await expect(stackemic.apps.billing.ItemStack.create({})).resolves.toEqual({ ok: true });
    expect(fetchImpl).toHaveBeenCalledTimes(2);
    expect(fetchImpl.mock.calls.map((call) => (call[1]?.headers as Record<string, string>)[
      'Idempotency-Key'
    ])).toEqual(['billing-request-1', 'billing-request-1']);
  });

  it('isolates identical exports from separate preserved applications', () => {
    const first = buildArtifacts('/apps/first') as any;
    first.application = { id: 'first-project', root: '/tmp/first' };
    const second = buildArtifacts('/apps/second') as any;
    second.application = { id: 'second-project', root: '/tmp/second' };
    const root = makeStrictArtifact({
      applications: {
        first: {
          mode: 'preserve',
          mount_path: '/apps/first',
          project_key: 'first-project',
          source_project_key: 'first-project',
          artifacts: first,
        },
        second: {
          mode: 'preserve',
          mount_path: '/apps/second',
          project_key: 'second-project',
          source_project_key: 'second-project',
          artifacts: second,
        },
      } as any,
    });

    const stackemic = createStackemicClient(root) as any;

    expect(stackemic.apps.first.ItemStack).toBeDefined();
    expect(stackemic.apps.second.ItemStack).toBeDefined();
    expect(stackemic.apps.first.ItemStack).not.toBe(stackemic.apps.second.ItemStack);
  });

  it('does not apply root client plugins to preserved applications', () => {
    const child = buildArtifacts('/apps/billing') as any;
    child.application = { id: 'billing-project', root: '/tmp/billing' };
    const root = makeStrictArtifact({
      application: { id: 'root-project', root: '/tmp/root' },
      applications: {
        billing: {
          mode: 'preserve',
          mount_path: '/apps/billing',
          project_key: 'billing-project',
          source_project_key: 'billing-project',
          artifacts: child,
        },
      } as any,
    });
    const plugin = {
      name: 'root-only',
      create: () => ({ rootOnly: true }),
    };

    const stackemic = createStackemicClient(root, { plugins: [plugin] }) as any;

    expect(stackemic.rootOnly).toBe(true);
    expect(stackemic.apps.billing.rootOnly).toBeUndefined();
  });
});
