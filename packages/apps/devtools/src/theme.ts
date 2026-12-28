export type ThemeMode = 'light' | 'dark' | 'auto'
export type EffectiveTheme = 'light' | 'dark'

export const THEME_STORAGE_KEY = 'stackemic.devtools.theme'

export function readStoredTheme(storage: Storage): ThemeMode | null {
  const value = storage.getItem(THEME_STORAGE_KEY)
  return value === 'light' || value === 'dark' || value === 'auto' ? value : null
}

export function resolveSystemTheme(): EffectiveTheme {
  if (typeof window === 'undefined') return 'light'
  return window.matchMedia('(prefers-color-scheme: dark)').matches ? 'dark' : 'light'
}

export function resolveInitialTheme(): ThemeMode {
  if (typeof window === 'undefined') return 'auto'
  return readStoredTheme(window.localStorage) ?? 'auto'
}

export function resolveEffectiveTheme(theme: ThemeMode, systemTheme: EffectiveTheme): EffectiveTheme {
  if (theme === 'auto') return systemTheme
  return theme
}

export function applyTheme(theme: EffectiveTheme): void {
  if (typeof document === 'undefined') return
  const root = document.documentElement
  root.classList.toggle('dark', theme === 'dark')
  root.style.colorScheme = theme
}
