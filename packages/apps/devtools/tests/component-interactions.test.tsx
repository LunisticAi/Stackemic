import {
  afterEach,
  beforeEach,
  describe,
  expect,
  it,
  vi,
} from 'vitest'
import {
  act,
  useRef,
} from 'react'
import { createRoot, type Root } from 'react-dom/client'

import { MetadataGroupSection } from '../src/components/MetadataGroupSection'
import {
  SIDEBAR_WIDTH_STORAGE_KEY,
} from '../src/sidebarLayout'
import { useSidebarWidth } from '../src/useSidebarWidth'

function SidebarHarness({ attachShell = true }: { attachShell?: boolean }) {
  const shellRef = useRef<HTMLDivElement | null>(null)
  const {
    sidebarWidth,
    isResizingSidebar,
    handleSidebarResizeStart,
    handleSidebarResizeKeyDown,
  } = useSidebarWidth(shellRef)

  const separator = (
    <div
      data-testid="separator"
      role="separator"
      tabIndex={0}
      onPointerDown={handleSidebarResizeStart}
      onKeyDown={handleSidebarResizeKeyDown}
    />
  )

  return (
    <div>
      <output data-testid="sidebar-width">{sidebarWidth}</output>
      <output data-testid="resize-state">{String(isResizingSidebar)}</output>
      {attachShell ? (
        <div data-testid="shell" ref={shellRef}>
          {separator}
        </div>
      ) : separator}
    </div>
  )
}

describe('interactive DevTools components', () => {
  let container: HTMLDivElement
  let root: Root

  beforeEach(() => {
    ;(globalThis as unknown as { IS_REACT_ACT_ENVIRONMENT: boolean }).IS_REACT_ACT_ENVIRONMENT =
      true
    window.localStorage.clear()
    Object.defineProperty(window, 'innerWidth', {
      configurable: true,
      value: 1280,
    })
    container = document.createElement('div')
    document.body.appendChild(container)
    root = createRoot(container)
  })

  afterEach(() => {
    act(() => {
      root.unmount()
    })
    container.remove()
    window.localStorage.clear()
    document.body.style.userSelect = ''
    document.body.style.cursor = ''
    vi.restoreAllMocks()
  })

  it('reveals and hides collapsible metadata while preserving empty-value labels', async () => {
    await act(async () => {
      root.render(
        <MetadataGroupSection
          sectionLabel="Runtime"
          title="Adapter metadata"
          collapsible
          groups={[
            { label: 'Transports', values: ['http', 'websocket'] },
            { label: 'Capabilities', values: [], emptyLabel: 'No capabilities' },
          ]}
        />,
      )
    })

    const trigger = container.querySelector('button')
    expect(trigger).toBeTruthy()
    expect(trigger?.getAttribute('data-group-labels')).toBe('Transports | Capabilities')
    expect(container.textContent).toContain('Show')
    expect(container.textContent).not.toContain('websocket')

    await act(async () => {
      trigger?.dispatchEvent(new MouseEvent('click', { bubbles: true }))
    })

    expect(container.textContent).toContain('Hide')
    expect(container.textContent).toContain('http')
    expect(container.textContent).toContain('websocket')
    expect(container.textContent).toContain('No capabilities')

    await act(async () => {
      trigger?.dispatchEvent(new MouseEvent('click', { bubbles: true }))
    })
    expect(container.textContent).toContain('Show')
    expect(container.textContent).not.toContain('No capabilities')
  })

  it('renders non-collapsible metadata and the default empty label', async () => {
    await act(async () => {
      root.render(
        <MetadataGroupSection
          sectionLabel="Plugin"
          title="Plugin metadata"
          groups={[
            { label: 'Contributions', values: ['endpoint'] },
            { label: 'Requirements', values: [] },
          ]}
        />,
      )
    })

    expect(container.querySelector('button')).toBeNull()
    expect(container.textContent).toContain('2 groups')
    expect(container.textContent).toContain('endpoint')
    expect(container.textContent).toContain('None')
  })

  it('restores, resizes, clamps, persists, and cleans up sidebar width', async () => {
    window.localStorage.setItem(SIDEBAR_WIDTH_STORAGE_KEY, '500')
    await act(async () => {
      root.render(<SidebarHarness />)
    })

    const shell = container.querySelector<HTMLElement>('[data-testid="shell"]')
    vi.spyOn(shell!, 'getBoundingClientRect').mockReturnValue({
      x: 30,
      y: 0,
      top: 0,
      right: 1230,
      bottom: 800,
      left: 30,
      width: 1200,
      height: 800,
      toJSON: () => ({}),
    })
    const separator = container.querySelector<HTMLElement>('[data-testid="separator"]')
    expect(container.querySelector('[data-testid="sidebar-width"]')?.textContent).toBe('500')

    const leftKey = new KeyboardEvent('keydown', {
      bubbles: true,
      cancelable: true,
      key: 'ArrowLeft',
    })
    await act(async () => {
      separator?.dispatchEvent(leftKey)
    })
    expect(leftKey.defaultPrevented).toBe(true)
    expect(container.querySelector('[data-testid="sidebar-width"]')?.textContent).toBe('476')

    const rightKey = new KeyboardEvent('keydown', {
      bubbles: true,
      cancelable: true,
      key: 'ArrowRight',
    })
    await act(async () => {
      separator?.dispatchEvent(rightKey)
    })
    expect(rightKey.defaultPrevented).toBe(true)
    expect(container.querySelector('[data-testid="sidebar-width"]')?.textContent).toBe('500')

    const pointerDown = new MouseEvent('pointerdown', {
      bubbles: true,
      cancelable: true,
      clientX: 430,
    })
    await act(async () => {
      separator?.dispatchEvent(pointerDown)
    })
    expect(pointerDown.defaultPrevented).toBe(true)
    expect(container.querySelector('[data-testid="sidebar-width"]')?.textContent).toBe('400')
    expect(container.querySelector('[data-testid="resize-state"]')?.textContent).toBe('true')
    expect(document.body.style.userSelect).toBe('none')
    expect(document.body.style.cursor).toBe('col-resize')

    await act(async () => {
      window.dispatchEvent(
        new MouseEvent('pointermove', { bubbles: true, clientX: 900 }),
      )
    })
    expect(container.querySelector('[data-testid="sidebar-width"]')?.textContent).toBe('560')
    expect(window.localStorage.getItem(SIDEBAR_WIDTH_STORAGE_KEY)).toBe('560')

    await act(async () => {
      window.dispatchEvent(new MouseEvent('pointerup', { bubbles: true }))
    })
    expect(container.querySelector('[data-testid="resize-state"]')?.textContent).toBe('false')
    expect(document.body.style.userSelect).toBe('')
    expect(document.body.style.cursor).toBe('')
  })

  it('ignores pointer resizing below desktop width', async () => {
    Object.defineProperty(window, 'innerWidth', {
      configurable: true,
      value: 900,
    })
    await act(async () => {
      root.render(<SidebarHarness />)
    })
    const shell = container.querySelector<HTMLElement>('[data-testid="shell"]')
    vi.spyOn(shell!, 'getBoundingClientRect').mockReturnValue({
      x: 0,
      y: 0,
      top: 0,
      right: 1200,
      bottom: 800,
      left: 0,
      width: 1200,
      height: 800,
      toJSON: () => ({}),
    })
    const event = new MouseEvent('pointerdown', {
      bubbles: true,
      cancelable: true,
      clientX: 500,
    })

    await act(async () => {
      container.querySelector('[data-testid="separator"]')?.dispatchEvent(event)
    })

    expect(event.defaultPrevented).toBe(false)
    expect(container.querySelector('[data-testid="resize-state"]')?.textContent).toBe('false')
    expect(container.querySelector('[data-testid="sidebar-width"]')?.textContent).toBe('384')
  })

  it('uses fallback bounds while resizing before a shell is attached', async () => {
    await act(async () => {
      root.render(<SidebarHarness attachShell={false} />)
    })
    const separator = container.querySelector('[data-testid="separator"]')

    await act(async () => {
      separator?.dispatchEvent(
        new MouseEvent('pointerdown', {
          bubbles: true,
          cancelable: true,
          clientX: 480,
        }),
      )
    })
    expect(container.querySelector('[data-testid="sidebar-width"]')?.textContent).toBe('384')
    expect(container.querySelector('[data-testid="resize-state"]')?.textContent).toBe('true')

    await act(async () => {
      window.dispatchEvent(new MouseEvent('pointermove', { clientX: 200 }))
      window.dispatchEvent(new MouseEvent('pointerup'))
    })
    expect(container.querySelector('[data-testid="sidebar-width"]')?.textContent).toBe('320')
    expect(container.querySelector('[data-testid="resize-state"]')?.textContent).toBe('false')
  })
})
