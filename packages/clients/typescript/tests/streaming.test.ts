import { describe, expect, it, vi } from 'vitest';

import { createStackemicClient } from '../src/bundle.js';
import { StackemicStreamError } from '../src/runtime.js';
import { makeStrictArtifact } from './helpers/strict-fixture.js';

function streamArtifacts() {
  return makeStrictArtifact({
    endpoints: {
      'Events.watch': {
        id: 'Events.watch',
        method: 'GET',
        path: '/events',
        summary: null,
        description: null,
        tags: [],
        path_params: [],
        query_params: [],
        request_required: false,
        request_schema: null,
        response_schema: null,
        response_transport: 'sse',
        stream_item_schema: {
          type: 'object',
          properties: {
            message: { type: 'string' },
          },
          required: ['message'],
          additionalProperties: false,
        },
        success_status: '200',
        options: { stream: true, is_async: true },
        error_contract: {},
        related_methods: [],
      },
    },
    stacks: {
      'demo:Events': {
        export_name: 'EventsStack',
        model_name: 'Events',
        module: 'demo',
        methods: {
          watch: {
            endpoint_id: 'Events.watch',
            http_method: 'GET',
            path: '/events',
            path_params: [],
            query_params: [],
            has_body: false,
            response_schema: null,
          },
        },
      },
    },
    exports: { EventsStack: 'demo:Events' },
    models: { 'demo:Events': { module: 'demo', name: 'Events' } },
  } as any);
}

function sseResponse(chunks: Uint8Array[], onCancel?: () => void): Response {
  return new Response(
    new ReadableStream<Uint8Array>({
      start(controller) {
        for (const chunk of chunks) controller.enqueue(chunk);
        controller.close();
      },
      cancel() {
        onCancel?.();
      },
    }),
    { status: 200, headers: { 'content-type': 'text/event-stream; charset=utf-8' } },
  );
}

describe('streaming endpoints', () => {
  it('parses fragmented UTF-8, CRLF, comments, multiline data, ids, and retry metadata', async () => {
    const encoded = new TextEncoder().encode(
      ': ignored\r\nid: evt-1\r\nevent: update\r\nretry: 250\r\ndata: {"message":\r\n' +
        'data: "héllo"}\r\n\r\n',
    );
    const split = encoded.findIndex((value) => value === 0xc3) + 1;
    const fetchImpl = vi.fn(async () =>
      sseResponse([encoded.slice(0, split), encoded.slice(split)]),
    ) as unknown as typeof fetch;
    const client = createStackemicClient(streamArtifacts(), { fetchImpl });

    const stream = await client.EventsStack.watch();
    const frames = [];
    for await (const frame of stream) frames.push(frame);

    expect(frames).toEqual([
      {
        event: 'update',
        id: 'evt-1',
        retry: 250,
        data: { message: 'héllo' },
      },
    ]);
  });

  it('yields before the response body completes and cancels on early return', async () => {
    let controller!: ReadableStreamDefaultController<Uint8Array>;
    const cancelled = vi.fn();
    const body = new ReadableStream<Uint8Array>({
      start(value) {
        controller = value;
      },
      cancel() {
        cancelled();
      },
    });
    const fetchImpl = vi.fn(async () =>
      new Response(body, {
        status: 200,
        headers: { 'content-type': 'text/event-stream' },
      }),
    ) as unknown as typeof fetch;
    const client = createStackemicClient(streamArtifacts(), { fetchImpl });
    const stream = await client.EventsStack.watch();
    const iterator = stream[Symbol.asyncIterator]();
    const first = iterator.next();

    controller.enqueue(new TextEncoder().encode('data: {"message":"first"}\n\n'));
    await expect(first).resolves.toEqual({
      done: false,
      value: { data: { message: 'first' } },
    });
    await iterator.return?.();
    expect(cancelled).toHaveBeenCalledTimes(1);
  });

  it('dispatches the final unterminated event at EOF', async () => {
    const client = createStackemicClient(streamArtifacts(), {
      fetchImpl: (async () =>
        sseResponse([
          new TextEncoder().encode(
            'event: final\nid: evt-final\ndata: {"message":"done"}',
          ),
        ])) as typeof fetch,
    });

    const frames = [];
    for await (const frame of await client.EventsStack.watch()) {
      frames.push(frame);
    }

    expect(frames).toEqual([
      {
        event: 'final',
        id: 'evt-final',
        data: { message: 'done' },
      },
    ]);
  });

  it('cancels a pending read through the public stream API', async () => {
    const cancelled = vi.fn();
    const body = new ReadableStream<Uint8Array>({
      cancel() {
        cancelled();
      },
    });
    const client = createStackemicClient(streamArtifacts(), {
      fetchImpl: (async () =>
        new Response(body, {
          status: 200,
          headers: { 'content-type': 'text/event-stream' },
        })) as typeof fetch,
    });
    const stream = await client.EventsStack.watch();
    const pending = stream[Symbol.asyncIterator]().next();

    await stream.cancel('consumer stopped');

    await expect(pending).resolves.toEqual({ done: true, value: undefined });
    expect(cancelled).toHaveBeenCalledTimes(1);
  });

  it('rejects missing bodies, non-SSE responses, HTTP failures, and server error events', async () => {
    const artifacts = streamArtifacts();
    const cases: Array<[typeof fetch, RegExp | typeof StackemicStreamError]> = [
      [
        (async () =>
          new Response(null, {
            status: 204,
            headers: { 'content-type': 'text/event-stream' },
          })) as typeof fetch,
        /body/i,
      ],
      [
        (async () =>
          new Response(null, {
            status: 200,
            headers: { 'content-type': 'text/event-stream' },
          })) as typeof fetch,
        /body/i,
      ],
      [
        (async () =>
          new Response('[]', {
            status: 200,
            headers: { 'content-type': 'application/json' },
          })) as typeof fetch,
        /text\/event-stream/i,
      ],
      [(async () => new Response('nope', { status: 503 })) as typeof fetch, /503/],
    ];

    for (const [fetchImpl, expected] of cases) {
      const client = createStackemicClient(artifacts, { fetchImpl });
      await expect(client.EventsStack.watch()).rejects.toThrow(expected as any);
    }

    const cancelled = vi.fn();
    const errorBody = new ReadableStream<Uint8Array>({
      start(controller) {
        controller.enqueue(
          new TextEncoder().encode(
            'event: error\ndata: {"code":"stream_failed","message":"boom"}\n\n',
          ),
        );
      },
      cancel() {
        cancelled();
      },
    });
    const client = createStackemicClient(artifacts, {
      fetchImpl: (async () =>
        new Response(errorBody, {
          status: 200,
          headers: { 'content-type': 'text/event-stream' },
        })) as typeof fetch,
    });
    const stream = await client.EventsStack.watch();
    await expect(async () => {
      for await (const _frame of stream) {
        // Error events never reach consumers as successful frames.
      }
    }).rejects.toBeInstanceOf(StackemicStreamError);
    expect(cancelled).toHaveBeenCalledTimes(1);
  });
});
