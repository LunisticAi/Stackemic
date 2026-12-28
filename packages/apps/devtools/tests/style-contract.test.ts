import { createHash } from 'node:crypto'
import { existsSync, readdirSync, readFileSync } from 'node:fs'
import { resolve } from 'node:path'
import { describe, expect, it } from 'vitest'

const packageRoot = process.cwd()

describe('Tailwind 4 theme contract', () => {
  it('uses class-driven dark mode without a legacy JavaScript config', () => {
    const css = readFileSync(resolve(packageRoot, 'src/index.css'), 'utf8')

    expect(css).toContain(
      '@custom-variant dark (&:where(.dark, .dark *));',
    )
    expect(existsSync(resolve(packageRoot, 'tailwind.config.cjs'))).toBe(false)
  })
})

describe('design-system token contract', () => {
  const read = (path: string) => readFileSync(resolve(packageRoot, path), 'utf8')
  const componentSources = () =>
    (readdirSync(resolve(packageRoot, 'src'), { recursive: true }) as string[])
      .filter((path) => /\.(tsx|ts)$/.test(path) && !path.startsWith('generated'))
      .map((path) => ({ path, source: read(`src/${path}`) }))

  it('loads the dispatched Stackemic site tokens', () => {
    expect(read('src/index.css')).toContain('@import "./generated/lunisticai/website/stackemic/theme.css";')
    expect(read('index.html')).toContain('data-site-key="stackemic"')
    expect(existsSync(resolve(packageRoot, 'src/generated/lunisticai/manifest.json'))).toBe(true)
  })

  it('keeps the dispatched design-system snapshot complete', () => {
    const manifest = JSON.parse(read('src/generated/lunisticai/manifest.json')) as { files: Record<string, string> }
    const missingOrChanged = Object.entries(manifest.files).filter(([path, checksum]) => {
      const file = resolve(packageRoot, 'src/generated/lunisticai', path)
      return !existsSync(file) || createHash('sha256').update(readFileSync(file)).digest('hex') !== checksum
    })
    expect(missingOrChanged.map(([path]) => path)).toEqual([])
  })

  it('maps Tailwind radii and shadows to design-system tokens', () => {
    const css = read('src/index.css')
    for (const declaration of [
      '--radius-lg: var(--control-radius);',
      '--radius-2xl: var(--frame-radius);',
      '--radius-pill: var(--control-radius);',
      '--shadow-sm: var(--shadow-control-rest);',
      '--shadow-panel: var(--frame-shadow);',
    ]) {
      expect(css).toContain(declaration)
    }
  })

  it('draws thin scrollbars in the brand colors', () => {
    const css = read('src/index.css')
    expect(css).toContain('scrollbar-color: rgb(var(--accent-primary) / 0.5) rgb(var(--surface-primary) / 0.6);')
    expect(css).toMatch(/\*,\s*::before,\s*::after\s*\{\s*scrollbar-width: thin;/)
  })

  it('uses no fixed radii, shadows, or palette colors in components', () => {
    for (const { path, source } of componentSources()) {
      const withoutSpinner = source.replace(/animate-spin rounded-full/g, 'animate-spin')
      expect(withoutSpinner, path).not.toMatch(/\brounded-full\b|rounded-\[|shadow-\[|#[0-9a-fA-F]{6}\b/)
    }
  })
})
