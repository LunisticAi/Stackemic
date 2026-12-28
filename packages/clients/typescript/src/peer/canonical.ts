import { utf8 } from './bytes.js';
import { ProtocolError } from './errors.js';

const SHORT_ESCAPES: Record<string, string> = {
  '"': '\\"',
  '\\': '\\\\',
  '\n': '\\n',
  '\r': '\\r',
  '\t': '\\t',
  '\b': '\\b',
  '\f': '\\f',
};

/** A JSON string like Python `json.dumps(ensure_ascii=True)`: every character outside " "..."~" is escaped. */
function quote(text: string): string {
  let out = '"';
  for (let index = 0; index < text.length; index += 1) {
    const char = text[index];
    const unit = text.charCodeAt(index);
    if (char in SHORT_ESCAPES) {
      out += SHORT_ESCAPES[char];
    } else if (unit < 0x20 || unit > 0x7e) {
      out += `\\u${unit.toString(16).padStart(4, '0')}`;
    } else {
      out += char;
    }
  }
  return `${out}"`;
}

function compareCodePoints(left: string, right: string): number {
  const a = Array.from(left);
  const b = Array.from(right);
  const length = Math.min(a.length, b.length);
  for (let index = 0; index < length; index += 1) {
    const difference =
      (a[index].codePointAt(0) as number) - (b[index].codePointAt(0) as number);
    if (difference !== 0) {
      return difference;
    }
  }
  return a.length - b.length;
}

function render(value: unknown): string {
  if (value === null) {
    return 'null';
  }
  switch (typeof value) {
    case 'boolean':
      return value ? 'true' : 'false';
    case 'number':
      if (!Number.isSafeInteger(value)) {
        throw new ProtocolError('canonical JSON takes safe integers only');
      }
      return String(value);
    case 'string':
      return quote(value);
    case 'object': {
      if (Array.isArray(value)) {
        return `[${value.map(render).join(',')}]`;
      }
      const record = value as Record<string, unknown>;
      const keys = Object.keys(record)
        .filter((key) => record[key] !== undefined)
        .sort(compareCodePoints);
      return `{${keys.map((key) => `${quote(key)}:${render(record[key])}`).join(',')}}`;
    }
    default:
      throw new ProtocolError(`canonical JSON cannot hold a ${typeof value}`);
  }
}

/** The bytes that Python `canonical_bytes` writes: sorted keys, no spaces, ASCII only. */
export function canonicalJson(value: unknown): Uint8Array {
  return utf8(render(value));
}
