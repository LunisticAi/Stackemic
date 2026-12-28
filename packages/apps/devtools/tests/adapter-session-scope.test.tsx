import { afterEach, beforeEach, describe, expect, it } from 'vitest'
import { act } from 'react'
import { createRoot, type Root } from 'react-dom/client'

import { AdapterRequirements } from '../src/components/AdapterRequirements'

describe('MCP session state scope requirement', () => {
  let container: HTMLDivElement
  let root: Root

  beforeEach(() => {
    ;(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true
    container = document.createElement('div')
    document.body.append(container)
    root = createRoot(container)
  })

  afterEach(() => {
    act(() => root.unmount())
    container.remove()
  })

  it('shows the scope of each transport and the one-token-per-client step', () => {
    act(() => {
      root.render(
        <AdapterRequirements
          requirements={[
            {
              id: 'fastmcp.default.requirement.capability.session-state',
              kind: 'capability',
              title: 'Session state scope',
              description: 'On 2026-07-28 connections, one session-state bucket belongs to one caller credential.',
              required: false,
              status: 'satisfied',
              evidence: 'stdio=process, streamable-http=credential',
              remediation: 'Give each client its own token (one token per client).',
              plugin_ids: [],
            },
          ]}
        />,
      )
    })

    expect(container.textContent).toContain('Session state scope')
    expect(container.textContent).toContain('Optional')
    expect(container.textContent).toContain('Evidence: stdio=process, streamable-http=credential')
    expect(container.textContent).toContain('Next step: Give each client its own token')
  })
})
