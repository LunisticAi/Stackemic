import { useEffect, useState } from 'react'

import {
  applyTheme,
  resolveEffectiveTheme,
  resolveInitialTheme,
  resolveSystemTheme,
  THEME_STORAGE_KEY,
  type EffectiveTheme,
  type ThemeMode,
} from './theme'

export function useThemeMode(): [ThemeMode, (theme: ThemeMode) => void, EffectiveTheme] {
  const [theme, setTheme] = useState<ThemeMode>(() => resolveInitialTheme())
  const [systemTheme, setSystemTheme] = useState<EffectiveTheme>(() => resolveSystemTheme())

  useEffect(() => {
    if (typeof window === 'undefined') return
    const media = window.matchMedia('(prefers-color-scheme: dark)')
    const onChange = () => setSystemTheme(media.matches ? 'dark' : 'light')
    onChange()
    media.addEventListener('change', onChange)
    return () => media.removeEventListener('change', onChange)
  }, [])

  useEffect(() => {
    if (typeof window === 'undefined') return
    applyTheme(resolveEffectiveTheme(theme, systemTheme))
    window.localStorage.setItem(THEME_STORAGE_KEY, theme)
  }, [systemTheme, theme])

  return [theme, setTheme, systemTheme]
}
