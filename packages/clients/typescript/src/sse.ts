export interface StackemicStreamEvent<T> {
  readonly data: T;
  readonly event?: string;
  readonly id?: string;
  readonly retry?: number;
}

export interface StackemicEventStream<T> extends AsyncIterable<StackemicStreamEvent<T>> {
  cancel(reason?: unknown): Promise<void>;
}

export class StackemicStreamError extends Error {
  readonly event: StackemicStreamEvent<unknown>;

  constructor(event: StackemicStreamEvent<unknown>) {
    const data = event.data;
    const message =
      data && typeof data === 'object' && 'message' in data
        ? String((data as { message?: unknown }).message ?? 'Stackemic stream failed')
        : typeof data === 'string'
          ? data
          : 'Stackemic stream failed';
    super(message);
    this.name = 'StackemicStreamError';
    this.event = event;
  }
}

interface EventState {
  data: string[];
  event?: string;
  id?: string;
  retry?: number;
}

function emptyEvent(): EventState {
  return { data: [] };
}

function decodeData(value: string): unknown {
  if (!value) return '';
  try {
    return JSON.parse(value);
  } catch {
    return value;
  }
}

function toEvent(state: EventState): StackemicStreamEvent<unknown> | null {
  if (state.data.length === 0) return null;
  const event: {
    data: unknown;
    event?: string;
    id?: string;
    retry?: number;
  } = {
    data: decodeData(state.data.join('\n')),
  };
  if (state.event !== undefined) event.event = state.event;
  if (state.id !== undefined) event.id = state.id;
  if (state.retry !== undefined) event.retry = state.retry;
  return event;
}

function consumeLine(state: EventState, line: string): void {
  if (!line || line.startsWith(':')) return;
  const colon = line.indexOf(':');
  const field = colon === -1 ? line : line.slice(0, colon);
  let value = colon === -1 ? '' : line.slice(colon + 1);
  if (value.startsWith(' ')) value = value.slice(1);
  if (field === 'data') {
    state.data.push(value);
  } else if (field === 'event') {
    state.event = value;
  } else if (field === 'id' && !value.includes('\0')) {
    state.id = value;
  } else if (field === 'retry' && /^\d+$/.test(value)) {
    state.retry = Number(value);
  }
}

function takeLine(buffer: string, eof: boolean): [string, string] | null {
  for (let index = 0; index < buffer.length; index += 1) {
    const char = buffer[index];
    if (char !== '\r' && char !== '\n') continue;
    if (char === '\r' && index === buffer.length - 1 && !eof) return null;
    const width = char === '\r' && buffer[index + 1] === '\n' ? 2 : 1;
    return [buffer.slice(0, index), buffer.slice(index + width)];
  }
  if (eof && buffer.length > 0) return [buffer, ''];
  return null;
}

async function* parseSse(
  reader: ReadableStreamDefaultReader<Uint8Array>,
): AsyncGenerator<StackemicStreamEvent<unknown>, void, void> {
  const decoder = new TextDecoder();
  let buffer = '';
  let state = emptyEvent();
  let eof = false;

  while (true) {
    if (!eof) {
      const next = await reader.read();
      eof = next.done;
      buffer += next.done
        ? decoder.decode()
        : decoder.decode(next.value, { stream: true });
    }

    let line: [string, string] | null;
    while ((line = takeLine(buffer, eof)) !== null) {
      buffer = line[1];
      if (line[0] === '') {
        const event = toEvent(state);
        state = emptyEvent();
        if (event) {
          if (event.event === 'error') throw new StackemicStreamError(event);
          yield event;
        }
      } else {
        consumeLine(state, line[0]);
      }
    }

    if (!eof) continue;
    const finalEvent = toEvent(state);
    if (finalEvent) {
      if (finalEvent.event === 'error') throw new StackemicStreamError(finalEvent);
      yield finalEvent;
    }
    return;
  }
}

export function createStackemicEventStream<T>(
  body: ReadableStream<Uint8Array>,
  abort: AbortController,
): StackemicEventStream<T> {
  const reader = body.getReader();
  let started = false;
  let closed = false;
  let finalized = false;

  const finalize = async (
    reason: unknown,
    cancelReader: boolean,
  ): Promise<void> => {
    if (finalized) return;
    finalized = true;
    closed = true;
    if (cancelReader) {
      if (!abort.signal.aborted) abort.abort(reason);
      try {
        await reader.cancel(reason);
      } catch {
        // The transport may already have closed the reader.
      }
    }
    try {
      reader.releaseLock();
    } catch {
      // A concurrent read can finish after cancellation; the reader is still closed.
    }
  };

  const cancel = async (reason?: unknown): Promise<void> =>
    finalize(reason, true);

  return {
    cancel,
    [Symbol.asyncIterator](): AsyncIterator<StackemicStreamEvent<T>> {
      if (started) {
        throw new Error('Stackemic event streams can only be consumed once');
      }
      started = true;
      const source = parseSse(reader);
      return {
        async next() {
          try {
            const result = await source.next();
            if (result.done) await finalize(undefined, false);
            return result as IteratorResult<StackemicStreamEvent<T>>;
          } catch (error) {
            await finalize(error, true);
            throw error;
          }
        },
        async return(value?: unknown) {
          await cancel(value);
          return { done: true, value: undefined };
        },
        async throw(error?: unknown) {
          await cancel(error);
          throw error;
        },
      };
    },
  };
}
