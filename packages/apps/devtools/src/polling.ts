export const HEALTHY_POLL_INTERVAL_MS = 2000
export const PROJECTS_POLL_INTERVAL_MS = 10000
const MAX_BACKOFF_MS = 30000

export function isPageVisible(): boolean {
  if (typeof document === 'undefined') return true
  return document.visibilityState === 'visible'
}

export function computeBackoffDelay(consecutiveErrors: number, baseIntervalMs: number = HEALTHY_POLL_INTERVAL_MS): number {
  if (consecutiveErrors <= 0) return baseIntervalMs
  const factor = 2 ** Math.min(consecutiveErrors, 4)
  return Math.min(baseIntervalMs * factor, MAX_BACKOFF_MS)
}
