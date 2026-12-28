export type MutableRecord = Record<string, unknown>

export function asMutableRecord(value: unknown): MutableRecord {
  if (!value || typeof value !== 'object' || Array.isArray(value)) {
    throw new TypeError('Expected mutable record fixture.')
  }
  return value as MutableRecord
}

export function cloneAsMutableRecord(value: unknown): MutableRecord {
  return asMutableRecord(structuredClone(value))
}

export function asMutableArray(value: unknown): unknown[] {
  if (!Array.isArray(value)) {
    throw new TypeError('Expected mutable array fixture.')
  }
  return value
}

export function childRecord(record: MutableRecord, key: string): MutableRecord {
  return asMutableRecord(record[key])
}

export function firstRecord(value: unknown): MutableRecord {
  const record = asMutableRecord(value)
  return asMutableRecord(Object.values(record)[0])
}

export const REMOVED = Symbol('removed field')

/** Set the value at a path of keys, or delete the last key when the value is `REMOVED`. */
export function setAtPath(record: MutableRecord, path: readonly (string | number)[], value: unknown): void {
  let owner = record as Record<string | number, unknown>
  for (const key of path.slice(0, -1)) owner = owner[key] as Record<string | number, unknown>
  const last = path[path.length - 1]
  if (value === REMOVED) delete owner[last]
  else owner[last] = value
}
