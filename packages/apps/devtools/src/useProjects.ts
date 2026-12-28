import { useEffect, useRef, useState } from 'react'

import { computeBackoffDelay, PROJECTS_POLL_INTERVAL_MS, isPageVisible } from './polling'
import { type ProjectEntry } from './sourceSelection'

export type ProjectsState = {
  projects: ProjectEntry[]
  loading: boolean
}

export function useProjects(enabled: boolean): ProjectsState {
  const [projects, setProjects] = useState<ProjectEntry[]>([])
  const [loading, setLoading] = useState(enabled)
  const timerRef = useRef<number | null>(null)
  const lastEtagRef = useRef<string | null>(null)
  const lastProjectsRef = useRef<string>('[]')

  useEffect(() => {
    if (!enabled) {
      setProjects([])
      setLoading(false)
      lastEtagRef.current = null
      lastProjectsRef.current = '[]'
      if (timerRef.current !== null) window.clearTimeout(timerRef.current)
      timerRef.current = null
      return
    }

    let cancelled = false
    let consecutiveErrors = 0
    setLoading(true)

    const refresh = async () => {
      try {
        if (!isPageVisible()) {
          if (!cancelled) {
            timerRef.current = window.setTimeout(() => {
              refresh().catch(() => undefined)
            }, PROJECTS_POLL_INTERVAL_MS)
          }
          return
        }
        const headers: Record<string, string> = {}
        if (lastEtagRef.current) {
          headers['If-None-Match'] = lastEtagRef.current
        }
        const response = await fetch('/stackemic/projects', { headers })
        if (response.status === 304) {
          consecutiveErrors = 0
          setLoading(false)
          return
        }
        if (!response.ok) {
          setProjects([])
          setLoading(false)
          consecutiveErrors += 1
          return
        }

        const payload = (await response.json()) as { projects?: unknown }
        if (!payload || !Array.isArray(payload.projects)) {
          setProjects([])
          setLoading(false)
          consecutiveErrors += 1
          return
        }

        const next = payload.projects.filter(
          (project): project is ProjectEntry =>
            Boolean(
              project &&
                typeof project === 'object' &&
                ((project as Partial<ProjectEntry>).source === 'live' ||
                  (project as Partial<ProjectEntry>).source === 'cache') &&
                typeof (project as Partial<ProjectEntry>).instance_id === 'string' &&
                typeof (project as Partial<ProjectEntry>).project_key === 'string' &&
                typeof (project as Partial<ProjectEntry>).app_name === 'string' &&
                typeof (project as Partial<ProjectEntry>).display_name === 'string' &&
                typeof (project as Partial<ProjectEntry>).last_seen_at === 'string',
            ),
        )

        const etag = response.headers.get('etag')
        const snapshot = JSON.stringify(next)
        if (etag) {
          lastEtagRef.current = etag
        }
        if (snapshot !== lastProjectsRef.current) {
          lastProjectsRef.current = snapshot
          setProjects(next)
        }
        consecutiveErrors = 0
        setLoading(false)
      } catch {
        setProjects([])
        setLoading(false)
        consecutiveErrors += 1
      } finally {
        if (!cancelled) {
          timerRef.current = window.setTimeout(() => {
            refresh().catch(() => undefined)
          }, computeBackoffDelay(consecutiveErrors, PROJECTS_POLL_INTERVAL_MS))
        }
      }
    }

    refresh().catch(() => undefined)

    return () => {
      cancelled = true
      if (timerRef.current !== null) window.clearTimeout(timerRef.current)
      timerRef.current = null
    }
  }, [enabled])

  return { projects, loading }
}
