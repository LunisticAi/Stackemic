import { useEffect, useRef, useState } from 'react'

import { assertDevtoolsViewV5, type DevtoolsViewV5 } from './devtoolsView'
import { computeBackoffDelay, HEALTHY_POLL_INTERVAL_MS, isPageVisible } from './polling'

export type WatchState = {
  src?: string | null
  lastUpdated?: number
  error?: string | null
  loading?: boolean
  runtimeOrigin?: string | null
}

function isRuntimeViewSource(endpoint: string): boolean {
  try {
    return new URL(endpoint, window.location.origin).pathname === '/stackemic/view'
  } catch {
    return false
  }
}

function resolveArtifactsUrl(sourceUrl: string): string | null {
  try {
    const url = new URL(sourceUrl, window.location.origin)
    if (!/^https?:$/.test(url.protocol)) return null
    return url.toString()
  } catch {
    return null
  }
}

function readRuntimeOrigin(response: Response): string | null {
  const value = response.headers.get('x-stackemic-runtime-origin')
  if (value === null) return null
  try {
    const url = new URL(value)
    if (!/^https?:$/.test(url.protocol) || url.username || url.password
      || url.pathname !== '/' || url.search || url.hash || url.origin !== value) {
      throw new Error()
    }
    return url.origin
  } catch {
    throw new Error('Invalid runtime origin response header.')
  }
}

export function useArtifacts(
  sourceUrl?: string | null,
  liveArtifactsEtag?: string | null,
): [DevtoolsViewV5 | null, (artifacts: DevtoolsViewV5 | null) => void, WatchState | null] {
  const [artifacts, setArtifacts] = useState<DevtoolsViewV5 | null>(null)
  const [watch, setWatch] = useState<WatchState | null>(null)
  const lastSourceRef = useRef<string | null>(null)
  const lastEtagRef = useRef<string | null>(null)
  const lastRuntimeOriginRef = useRef<string | null>(null)
  const lastErrorRef = useRef<string | null>(null)
  const hasLoadedRef = useRef(false)
  const timerRef = useRef<number | null>(null)
  const requestVersionRef = useRef(0)

  useEffect(() => {
    const requestVersion = requestVersionRef.current + 1
    requestVersionRef.current = requestVersion

    if (lastSourceRef.current !== (sourceUrl ?? null)) {
      lastSourceRef.current = sourceUrl ?? null
      lastEtagRef.current = null
      lastRuntimeOriginRef.current = null
      lastErrorRef.current = null
      hasLoadedRef.current = false
      setArtifacts(null)
    }

    if (!sourceUrl) {
      if (timerRef.current !== null) window.clearTimeout(timerRef.current)
      timerRef.current = null
      lastEtagRef.current = null
      lastRuntimeOriginRef.current = null
      lastErrorRef.current = null
      hasLoadedRef.current = false
      setArtifacts(null)
      setWatch(null)
      return
    }

    let cancelled = false
    let consecutiveErrors = 0
    const runtimeViewSource = isRuntimeViewSource(sourceUrl)
    setWatch({ src: sourceUrl, error: null, loading: true, runtimeOrigin: lastRuntimeOriginRef.current })

    const pull = async (endpoint: string) => {
      try {
        if (!isPageVisible()) {
          if (!cancelled) {
            timerRef.current = window.setTimeout(() => {
              pull(endpoint).catch(() => {})
            }, HEALTHY_POLL_INTERVAL_MS)
          }
          return
        }
        const headers: Record<string, string> = {}
        if (lastEtagRef.current) {
          headers['If-None-Match'] = lastEtagRef.current
        }
        const response = await fetch(endpoint, { cache: 'no-store', headers })
        if (requestVersionRef.current !== requestVersion) return
        if (response.status === 304) {
          const runtimeOrigin = readRuntimeOrigin(response)
          const originChanged = runtimeOrigin !== null && runtimeOrigin !== lastRuntimeOriginRef.current
          if (runtimeOrigin !== null) lastRuntimeOriginRef.current = runtimeOrigin
          consecutiveErrors = 0
          lastErrorRef.current = null
          setWatch((current) => ({
            src: endpoint,
            lastUpdated: originChanged ? Date.now() : current?.lastUpdated,
            error: null,
            loading: false,
            runtimeOrigin: runtimeOrigin ?? current?.runtimeOrigin ?? lastRuntimeOriginRef.current,
          }))
          return
        }
        if (!response.ok) throw new Error(`${response.status} ${response.statusText}`)
        const etag = response.headers.get('etag')

        const raw: unknown = await response.json()
        if (requestVersionRef.current !== requestVersion) return

        assertDevtoolsViewV5(raw)
        const runtimeOrigin = readRuntimeOrigin(response)
        const firstLoad = !hasLoadedRef.current
        const etagChanged = Boolean(etag && etag !== lastEtagRef.current)
        if (etagChanged || (!etag && firstLoad)) {
          lastEtagRef.current = etag
          hasLoadedRef.current = true
          setArtifacts(raw)
        }
        const originChanged = runtimeOrigin !== lastRuntimeOriginRef.current
        lastRuntimeOriginRef.current = runtimeOrigin
        consecutiveErrors = 0
        lastErrorRef.current = null
        setWatch((current) => ({
          src: endpoint,
          lastUpdated: etagChanged || firstLoad || originChanged ? Date.now() : current?.lastUpdated,
          error: null,
          loading: false,
          runtimeOrigin,
        }))
      } catch (error: unknown) {
        if (requestVersionRef.current !== requestVersion) return
        consecutiveErrors += 1
        const message = String((error as Error)?.message || error)
        lastErrorRef.current = message
        setWatch((current) => ({
          src: endpoint,
          lastUpdated: current?.lastUpdated,
          error: message,
          loading: false,
          runtimeOrigin: current?.runtimeOrigin ?? lastRuntimeOriginRef.current,
        }))
      } finally {
        if (!cancelled && (!runtimeViewSource || consecutiveErrors > 0 || !hasLoadedRef.current)) {
          timerRef.current = window.setTimeout(() => {
            pull(endpoint).catch(() => {})
          }, computeBackoffDelay(consecutiveErrors))
        }
      }
    }

    const parsed = resolveArtifactsUrl(sourceUrl)
    if (!parsed) {
      lastEtagRef.current = null
      lastRuntimeOriginRef.current = null
      lastErrorRef.current = null
      hasLoadedRef.current = false
      setArtifacts(null)
      setWatch({ src: sourceUrl, error: 'Invalid artifacts URL.', loading: false, runtimeOrigin: null })
      return
    }

    pull(parsed).catch(() => {})

    return () => {
      cancelled = true
      if (timerRef.current !== null) window.clearTimeout(timerRef.current)
      timerRef.current = null
    }
  }, [sourceUrl, liveArtifactsEtag])

  return [artifacts, setArtifacts, watch]
}
