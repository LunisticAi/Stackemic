import { type KeyboardEvent as ReactKeyboardEvent, type PointerEvent as ReactPointerEvent, useEffect, useState } from 'react'

import {
  clampSidebarWidth,
  readStoredSidebarWidth,
  SIDEBAR_MAIN_MIN,
  SIDEBAR_RESIZE_STEP,
  SIDEBAR_WIDTH_DEFAULT,
  SIDEBAR_WIDTH_STORAGE_KEY,
} from './sidebarLayout'

export function useSidebarWidth(shellRef: React.RefObject<HTMLDivElement | null>) {
  const [sidebarWidth, setSidebarWidth] = useState<number>(() =>
    typeof window === 'undefined' ? SIDEBAR_WIDTH_DEFAULT : readStoredSidebarWidth(window.localStorage),
  )
  const [isResizingSidebar, setIsResizingSidebar] = useState(false)

  useEffect(() => {
    if (typeof window === 'undefined') return
    window.localStorage.setItem(SIDEBAR_WIDTH_STORAGE_KEY, String(sidebarWidth))
  }, [sidebarWidth])

  useEffect(() => {
    if (!isResizingSidebar) return

    const updateWidth = (clientX: number) => {
      const containerWidth = shellRef.current?.getBoundingClientRect().width ?? (SIDEBAR_WIDTH_DEFAULT + SIDEBAR_MAIN_MIN)
      setSidebarWidth(clampSidebarWidth(clientX - (shellRef.current?.getBoundingClientRect().left ?? 0), containerWidth))
    }

    const handlePointerMove = (event: PointerEvent) => updateWidth(event.clientX)
    const handlePointerUp = () => setIsResizingSidebar(false)

    window.addEventListener('pointermove', handlePointerMove)
    window.addEventListener('pointerup', handlePointerUp)
    document.body.style.userSelect = 'none'
    document.body.style.cursor = 'col-resize'

    return () => {
      window.removeEventListener('pointermove', handlePointerMove)
      window.removeEventListener('pointerup', handlePointerUp)
      document.body.style.userSelect = ''
      document.body.style.cursor = ''
    }
  }, [isResizingSidebar, shellRef])

  const resizeSidebarToClientX = (clientX: number) => {
    const shellBounds = shellRef.current?.getBoundingClientRect()
    if (!shellBounds) return
    setSidebarWidth(clampSidebarWidth(clientX - shellBounds.left, shellBounds.width))
  }

  const handleSidebarResizeStart = (event: ReactPointerEvent<HTMLDivElement>) => {
    if (window.innerWidth < 1024) return
    event.preventDefault()
    resizeSidebarToClientX(event.clientX)
    setIsResizingSidebar(true)
  }

  const handleSidebarResizeKeyDown = (event: ReactKeyboardEvent<HTMLDivElement>) => {
    const containerWidth = shellRef.current?.getBoundingClientRect().width ?? (SIDEBAR_WIDTH_DEFAULT + SIDEBAR_MAIN_MIN)
    if (event.key === 'ArrowLeft') {
      event.preventDefault()
      setSidebarWidth((current) => clampSidebarWidth(current - SIDEBAR_RESIZE_STEP, containerWidth))
    }
    if (event.key === 'ArrowRight') {
      event.preventDefault()
      setSidebarWidth((current) => clampSidebarWidth(current + SIDEBAR_RESIZE_STEP, containerWidth))
    }
  }

  return {
    sidebarWidth,
    isResizingSidebar,
    handleSidebarResizeStart,
    handleSidebarResizeKeyDown,
  }
}
