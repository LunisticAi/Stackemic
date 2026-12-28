import { describe, expect, it } from 'vitest'

import {
  DEMO_SOURCE_PREFIX,
  formatProjectLabel,
  PROJECT_SOURCE_PREFIX,
  resolveAutomaticProjectSelection,
  resolveSourceSelection,
  type ProjectEntry,
} from '../src/sourceSelection'

const project = (overrides: Partial<ProjectEntry> = {}): ProjectEntry => ({
  source: 'live',
  instance_id: 'instance-fallback',
  project_key: 'project-fallback',
  app_name: 'app-fallback',
  display_name: 'Display name',
  last_seen_at: '2026-07-27T00:00:00.000Z',
  ...overrides,
})

describe('source selection behavior', () => {
  it('names a project by its app, adds its folder when different, and marks cached projects', () => {
    expect(formatProjectLabel(null)).toBe('No project')
    expect(formatProjectLabel(project())).toBe('app-fallback (Display name)')
    expect(formatProjectLabel(project({ display_name: 'app-fallback' }))).toBe('app-fallback')
    expect(formatProjectLabel(project({ app_name: 'shop', display_name: 'schema' }))).toBe(
      'shop (schema)',
    )
    expect(formatProjectLabel(project({ source: 'cache' }))).toBe(
      'app-fallback (Display name, cached)',
    )
    expect(formatProjectLabel(project({ source: 'cache', display_name: '', app_name: '' }))).toBe(
      'project-fallback (cached)',
    )
    expect(formatProjectLabel(project({ display_name: '' }))).toBe('app-fallback')
    expect(formatProjectLabel(project({ display_name: '', app_name: '' }))).toBe(
      'project-fallback',
    )
    expect(
      formatProjectLabel(project({ display_name: '', app_name: '', project_key: '' })),
    ).toBe('instance-fallback')
  })

  it('decodes project, demo, empty, and unsupported picker values fail-closed', () => {
    expect(resolveSourceSelection(`${PROJECT_SOURCE_PREFIX}instance-42`)).toEqual({
      selectedInstanceId: 'instance-42',
      demoId: '',
    })
    expect(resolveSourceSelection(`${DEMO_SOURCE_PREFIX}exhaustive`)).toEqual({
      selectedInstanceId: null,
      demoId: 'exhaustive',
    })
    expect(resolveSourceSelection(PROJECT_SOURCE_PREFIX)).toEqual({
      selectedInstanceId: '',
      demoId: '',
    })
    expect(resolveSourceSelection(DEMO_SOURCE_PREFIX)).toEqual({
      selectedInstanceId: null,
      demoId: '',
    })
    expect(resolveSourceSelection('unsupported:value')).toEqual({
      selectedInstanceId: null,
      demoId: '',
    })
  })

  it('never lets project discovery replace an active demo selection', () => {
    const projects = [
      project({ instance_id: 'instance-1' }),
      project({ instance_id: 'instance-2' }),
    ]

    expect(resolveAutomaticProjectSelection(projects, null, 'exhaustive')).toBeNull()
    expect(resolveAutomaticProjectSelection(projects, 'instance-2', '')).toBe('instance-2')
    expect(resolveAutomaticProjectSelection(projects, 'missing', '')).toBe('instance-1')
    expect(resolveAutomaticProjectSelection([], 'instance-2', '')).toBeNull()
  })

  it('prefers a live runtime over cached projects for automatic selection', () => {
    const projects = [
      project({ source: 'cache', instance_id: 'cache:alpha', project_key: 'alpha' }),
      project({ source: 'live', instance_id: 'beta:4242', project_key: 'beta' }),
      project({ source: 'cache', instance_id: 'cache:gamma', project_key: 'gamma' }),
    ]

    expect(resolveAutomaticProjectSelection(projects, null, '')).toBe('beta:4242')
    expect(resolveAutomaticProjectSelection(projects, 'cache:gamma', '')).toBe('cache:gamma')
    expect(resolveAutomaticProjectSelection(projects.filter((p) => p.source === 'cache'), null, '')).toBe(
      'cache:alpha',
    )
  })
})
