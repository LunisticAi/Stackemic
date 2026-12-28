export const SIDEBAR_WIDTH_STORAGE_KEY = 'stackemic:devtools:sidebar-width'
export const SIDEBAR_WIDTH_DEFAULT = 384
export const SIDEBAR_WIDTH_MIN = 320
export const SIDEBAR_WIDTH_MAX = 640
export const SIDEBAR_MAIN_MIN = 640
export const SIDEBAR_RESIZE_STEP = 24

export function parseStoredSidebarWidth(raw: string | null | undefined): number | null {
  if (!raw) return null
  const value = Number.parseInt(raw, 10)
  if (!Number.isFinite(value)) return null
  return value
}

export function clampSidebarWidth(width: number, containerWidth: number): number {
  const fallbackContainerWidth = SIDEBAR_WIDTH_DEFAULT + SIDEBAR_MAIN_MIN
  const safeContainerWidth = Number.isFinite(containerWidth) && containerWidth > 0 ? containerWidth : fallbackContainerWidth
  const maxWidth = Math.max(
    SIDEBAR_WIDTH_MIN,
    Math.min(SIDEBAR_WIDTH_MAX, safeContainerWidth - SIDEBAR_MAIN_MIN),
  )
  return Math.min(Math.max(width, SIDEBAR_WIDTH_MIN), maxWidth)
}

export function readStoredSidebarWidth(storage?: Pick<Storage, 'getItem'> | null): number {
  const parsed = parseStoredSidebarWidth(storage?.getItem(SIDEBAR_WIDTH_STORAGE_KEY))
  if (parsed === null) return SIDEBAR_WIDTH_DEFAULT
  return Math.min(Math.max(parsed, SIDEBAR_WIDTH_MIN), SIDEBAR_WIDTH_MAX)
}

