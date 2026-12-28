import path from 'node:path'

import chokidar from 'chokidar'
import type { FSWatcher } from 'chokidar'

import { fetchStrictArtifactsFromUrl } from './artifacts.js'
import { artifactUrlForClient } from './client-url.js'
import { sync } from './sync.js'
import type { SyncOptions } from './node-types.js'

export function watchStackemicClient(
  options: SyncOptions,
  onError?: (error: Error) => void
): FSWatcher {
  const watcher = options.artifactsFile
    ? chokidar.watch(path.resolve(options.artifactsFile), {
        ignoreInitial: true,
        awaitWriteFinish: { stabilityThreshold: 250 },
      })
    : chokidar.watch([], { ignoreInitial: true })

  const runSync = () => {
    void sync(options).catch((error) => {
      const normalized = error instanceof Error ? error : new Error(String(error))
      if (onError) {
        onError(normalized)
      } else {
        console.error('[stackemic-client] sync failed:', normalized.message)
      }
    })
  }

  if (options.artifactsFile) {
    runSync()
    let pending = false
    watcher.on('all', () => {
      if (pending) return
      pending = true
      setTimeout(() => {
        pending = false
        runSync()
      }, 200)
    })
    console.log(`[stackemic-client] watching ${path.resolve(options.artifactsFile)} for updates...`)
    return watcher
  }

  let remoteEtag: string | null = null
  let pendingTimer: ReturnType<typeof setTimeout> | null = null
  let closed = false

  const scheduleNext = (delayMs = 2000) => {
    if (closed) return
    if (pendingTimer) {
      clearTimeout(pendingTimer)
    }
    pendingTimer = setTimeout(() => {
      pendingTimer = null
      void runRemoteSync()
    }, delayMs)
  }

  const runRemoteSync = async () => {
    const headers: Record<string, string> = {}
    if (remoteEtag) {
      headers['If-None-Match'] = remoteEtag
    }
    try {
      const result = await fetchStrictArtifactsFromUrl(
        artifactUrlForClient(
          options.artifactUrl ?? 'http://127.0.0.1:8000/_stackemic/artifacts',
          options.client,
        ),
        {
          allowNotModified: true,
          expectedSha256: options.expectedSha256,
          headers,
        }
      )
      remoteEtag = result.etag || remoteEtag
      if (result.status !== 304 && result.artifacts) {
        await sync(options, { artifacts: result.artifacts })
      }
    } catch (error) {
      const normalized = error instanceof Error ? error : new Error(String(error))
      if (onError) {
        onError(normalized)
      } else {
        console.error('[stackemic-client] sync failed:', normalized.message)
      }
    } finally {
      scheduleNext()
    }
  }

  void runRemoteSync()
  const originalClose = watcher.close.bind(watcher)
  watcher.close = async () => {
    closed = true
    if (pendingTimer) {
      clearTimeout(pendingTimer)
      pendingTimer = null
    }
    await originalClose()
  }
  console.log('[stackemic-client] polling artifact URL for updates...')
  return watcher
}
