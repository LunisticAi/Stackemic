import { describe, expect, it } from 'vitest'

import {
  clampSidebarWidth,
  parseStoredSidebarWidth,
  readStoredSidebarWidth,
  SIDEBAR_WIDTH_DEFAULT,
  SIDEBAR_WIDTH_MAX,
  SIDEBAR_WIDTH_MIN,
} from '../src/sidebarLayout'

describe('sidebar layout helpers', () => {
  it('parses valid stored widths and rejects invalid values', () => {
    expect(parseStoredSidebarWidth('448')).toBe(448)
    expect(parseStoredSidebarWidth('invalid')).toBeNull()
    expect(parseStoredSidebarWidth(null)).toBeNull()
  })

  it('clamps sidebar width to the configured bounds and available container width', () => {
    expect(clampSidebarWidth(200, 1400)).toBe(SIDEBAR_WIDTH_MIN)
    expect(clampSidebarWidth(900, 1400)).toBe(SIDEBAR_WIDTH_MAX)
    expect(clampSidebarWidth(900, 1000)).toBe(360)
  })

  it('reads persisted widths with a safe default', () => {
    expect(readStoredSidebarWidth({ getItem: () => '512' })).toBe(512)
    expect(readStoredSidebarWidth({ getItem: () => '9999' })).toBe(SIDEBAR_WIDTH_MAX)
    expect(readStoredSidebarWidth({ getItem: () => null })).toBe(SIDEBAR_WIDTH_DEFAULT)
  })
})

