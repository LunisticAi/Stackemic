import { describe, expect, it } from 'vitest';

import {
  createStackemicEventStream,
  StackemicStreamError,
  type StackemicStreamEvent,
} from '../src/sse.js';
import { websocketUrl } from '../src/websocket.js';

function stream(...chunks: string[]) {
  const encoder = new TextEncoder();
  return createStackemicEventStream<unknown>(
    new ReadableStream<Uint8Array>({
      start(controller) {
        for (const chunk of chunks) controller.enqueue(encoder.encode(chunk));
        controller.close();
      },
    }),
    new AbortController()
  );
}

async function read(...chunks: string[]): Promise<StackemicStreamEvent<unknown>[]> {
  const events: StackemicStreamEvent<unknown>[] = [];
  for await (const event of stream(...chunks)) events.push(event);
  return events;
}

describe('server-sent event parser', () => {
  it('reads each field, joins data lines, and ignores comments', async () => {
    expect(
      await read(': note\nevent: price\nid: 7\nretry: 250\ndata: {"a":\ndata: 1}\n\n')
    ).toEqual([{ data: { a: 1 }, event: 'price', id: '7', retry: 250 }]);
  });

  it('accepts each line ending, also when a chunk ends between CR and LF', async () => {
    expect(await read('data:1\r', '\n\r\ndata: 2\r\rdata: 3\n\n')).toEqual([
      { data: 1 },
      { data: 2 },
      { data: 3 },
    ]);
  });

  it('ignores an invalid id, an invalid retry, an unknown field, and an event without data', async () => {
    expect(
      await read('id: a\0b\nretry: soon\nother: x\ndata\n\nevent: empty\n\n')
    ).toEqual([{ data: '' }]);
  });

  it('gives the last event when the stream ends without an empty line', async () => {
    expect(await read('data: text')).toEqual([{ data: 'text' }]);
  });

  it.each([
    ['event: error\ndata: {"message":"No stock"}\n\n', 'No stock'],
    ['event: error\ndata: {"message":null}\n\n', 'Stackemic stream failed'],
    ['event: error\ndata: No stock\n\n', 'No stock'],
    ['event: error\ndata: 1', 'Stackemic stream failed'],
  ])('throws the error event %j', async (text, message) => {
    const failure = await read(text).catch((error: unknown) => error);
    expect(failure).toBeInstanceOf(StackemicStreamError);
    expect((failure as Error).message).toBe(message);
  });

  it('can be read only once', async () => {
    const events = stream('data: 1\n\n');
    for await (const event of events) expect(event.data).toBe(1);
    expect(() => events[Symbol.asyncIterator]()).toThrow('only be consumed once');
  });
});

describe('WebSocket URL', () => {
  it.each([
    ['https://a.test/live', 'wss://a.test/live'],
    ['http://a.test/live', 'ws://a.test/live'],
    ['wss://a.test/live', 'wss://a.test/live'],
    ['ws://a.test/live', 'ws://a.test/live'],
  ])('changes %s to %s', (value, expected) => {
    expect(websocketUrl(value)).toBe(expected);
  });

  it.each([
    ['ftp://a.test/live', 'requires an HTTP(S) or WS(S) URL'],
    ['https://user@a.test/live', 'Invalid WebSocket endpoint URL'],
    ['https://:secret@a.test/live', 'Invalid WebSocket endpoint URL'],
    ['https://a.test/live#part', 'Invalid WebSocket endpoint URL'],
  ])('rejects %s', (value, message) => {
    expect(() => websocketUrl(value)).toThrow(message);
  });
});
