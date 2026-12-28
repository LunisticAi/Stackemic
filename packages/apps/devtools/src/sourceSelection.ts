import { type DemoArtifactId } from './mockArtifacts'

export type ProjectSource = 'live' | 'cache'

export type ProjectEntry = {
  source: ProjectSource
  instance_id: string
  project_key: string
  app_name: string
  display_name: string
  last_seen_at: string
  artifacts_etag?: string | null
  artifacts_updated_at?: string | null
}

export const DEMO_SOURCE_PREFIX = 'demo:'
export const PROJECT_SOURCE_PREFIX = 'project:'

export function resolveAutomaticProjectSelection(
  projects: ProjectEntry[],
  selectedInstanceId: string | null,
  demoId: DemoArtifactId | '',
): string | null {
  if (demoId || projects.length === 0) return null
  if (
    selectedInstanceId &&
    projects.some((project) => project.instance_id === selectedInstanceId)
  ) {
    return selectedInstanceId
  }
  const live = projects.find((project) => project.source === 'live')
  return (live ?? projects[0]).instance_id
}

// The app name leads, so a search for the app finds it; the folder follows when it differs.
export function formatProjectLabel(project: ProjectEntry | null): string {
  if (!project) return 'No project'
  const name = project.app_name || project.project_key || project.display_name || project.instance_id
  const notes = [
    project.display_name && project.display_name !== name ? project.display_name : '',
    project.source === 'cache' ? 'cached' : '',
  ].filter(Boolean)
  return notes.length ? `${name} (${notes.join(', ')})` : name
}

export function resolveSourceSelection(
  value: string,
): { demoId: DemoArtifactId | ''; selectedInstanceId: string | null } {
  if (value.startsWith(PROJECT_SOURCE_PREFIX)) {
    return {
      selectedInstanceId: value.slice(PROJECT_SOURCE_PREFIX.length),
      demoId: '',
    }
  }
  if (value.startsWith(DEMO_SOURCE_PREFIX)) {
    return {
      selectedInstanceId: null,
      demoId: value.slice(DEMO_SOURCE_PREFIX.length) as DemoArtifactId,
    }
  }
  return { demoId: '', selectedInstanceId: null }
}
