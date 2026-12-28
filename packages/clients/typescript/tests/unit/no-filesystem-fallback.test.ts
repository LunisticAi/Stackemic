import fs from 'node:fs/promises'
import path from 'node:path'

import { describe, expect, it } from 'vitest'

describe('Vite plugin project-key guard', () => {
  it('keeps only the project-key cache path', async () => {
    const sourcePath = path.resolve(process.cwd(), 'src/plugins/vite.ts')
    const source = await fs.readFile(sourcePath, 'utf8')
    const projectCacheSource = await fs.readFile(
      path.resolve(process.cwd(), 'src/project-cache.ts'),
      'utf8',
    )

    expect(source).toContain('projectKey: string')
    expect(source).toContain("loadStrictArtifactsForProjectKey(projectKey, client)")
    expect(projectCacheSource).toContain("loadArtifactJson(project, 'clients')")
    expect(projectCacheSource).not.toContain('client_artifacts')
    expect(projectCacheSource).not.toContain('getProjectsDirs')
    expect(source).not.toContain('artifactUrl')
    expect(source).not.toContain('devServerUrl')
    expect(source).not.toContain('fetchWithTimeout')
    expect(source).not.toContain('STACKEMIC_BACKEND_URL')
    expect(source).not.toContain('VITE_BACKEND_URL')
  })
})
