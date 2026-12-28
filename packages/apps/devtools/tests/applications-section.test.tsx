import { describe, expect, it } from 'vitest'
import { renderToStaticMarkup } from 'react-dom/server'

import { ApplicationsSection } from '../src/components/ApplicationsSection'

describe('ApplicationsSection', () => {
  it('shows composition mode, child project identity, mount, and runtime state', () => {
    const html = renderToStaticMarkup(
      <ApplicationsSection
        applications={{
          mcp: {
            name: 'mcp',
            mode: 'preserve',
            mount_path: '/apps/mcp',
            project_key: 'mcp-project',
            runtime_status: 'ready',
          },
          workflows: {
            name: 'workflows',
            mode: 'merge',
            mount_path: null,
            project_key: 'workflow-project',
            runtime_status: 'assembled',
          },
        }}
      />,
    )

    expect(html).toContain('Applications')
    expect(html).toContain('2 composed')
    expect(html).toContain('mcp')
    expect(html).toContain('preserve')
    expect(html).toContain('/apps/mcp')
    expect(html).toContain('mcp-project')
    expect(html).toContain('ready')
    expect(html).toContain('workflows')
    expect(html).toContain('merge')
  })
})
