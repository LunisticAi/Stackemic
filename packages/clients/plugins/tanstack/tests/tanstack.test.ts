import { describe, expect, it, vi } from 'vitest';

import { createTanstackHelpersFactory } from '../src/helpers.js';

const endpointMap = {
  'Item.list': { pathParams: [], queryParams: [] },
  'Item.create': { pathParams: [], queryParams: [] },
} as const;

describe('@lunisticai/stackemic-tanstack', () => {
  it('builds stable query keys and executes query options', async () => {
    const request = vi.fn().mockResolvedValue({ items: [{ id: 1 }] });
    const helpers = createTanstackHelpersFactory(endpointMap)(
      { request } as never,
    );

    const options = helpers.queryOptions('Item.list', {
      query: { page: 2 },
    } as never);

    expect(options.queryKey).toEqual(['stackemic', 'Item.list', null, { page: 2 }]);
    await expect(options.queryFn?.({} as never)).resolves.toEqual({ items: [{ id: 1 }] });
    expect(request).toHaveBeenCalledWith('Item.list', { query: { page: 2 } });
  });

  it('executes mutation options with supplied request initialization', async () => {
    const request = vi.fn().mockResolvedValue({ id: 1 });
    const helpers = createTanstackHelpersFactory(endpointMap)(
      { request } as never,
    );

    const options = helpers.mutationOptions('Item.create');
    await expect(
      options.mutationFn?.({ init: { body: { name: 'Widget' } } }),
    ).resolves.toEqual({ id: 1 });
    expect(request).toHaveBeenCalledWith('Item.create', { body: { name: 'Widget' } });
  });

  it('delegates invalidation and prefetch to QueryClient', async () => {
    const request = vi.fn().mockResolvedValue({ items: [] });
    const helpers = createTanstackHelpersFactory(endpointMap)(
      { request } as never,
    );
    const queryClient = {
      invalidateQueries: vi.fn().mockResolvedValue(undefined),
      prefetchQuery: vi.fn().mockResolvedValue(undefined),
    };

    await helpers.invalidate(queryClient as never, 'Item.list');
    await helpers.prefetch(queryClient as never, 'Item.list');

    expect(queryClient.invalidateQueries).toHaveBeenCalledWith({
      queryKey: ['stackemic', 'Item.list', null, null],
    });
    expect(queryClient.prefetchQuery).toHaveBeenCalledWith(
      expect.objectContaining({
        queryKey: ['stackemic', 'Item.list', null, null],
      }),
    );
  });
});
