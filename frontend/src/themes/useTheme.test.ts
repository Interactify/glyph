import { describe, it, expect, beforeEach, afterEach, vi } from 'vitest'
import { renderHook, act } from '@testing-library/react'

vi.mock('../lib/api', () => ({ api: {} }))

import { useSettings } from '../store/settings'
import { useAppliedTheme, cachedThemeId, THEME_CACHE_KEY, THEME_TOKENS_CACHE_KEY } from './useTheme'
import { MOTION_CACHE_KEY } from '../motion/useMotion'
import { DEFAULT_THEME_ID, getTheme } from './index'

const setChoice = (ui_theme: string | undefined) =>
  useSettings.setState((s) => ({ settings: { ...s.settings, ui_theme } }))

beforeEach(() => {
  setChoice(undefined)
  delete document.documentElement.dataset.theme
  for (const name of Object.keys(getTheme(DEFAULT_THEME_ID).tokens)) {
    document.documentElement.style.removeProperty(name)
  }
  localStorage.clear()
})

describe('cachedThemeId', () => {
  it('reads what was cached under the one key', () => {
    localStorage.setItem(THEME_CACHE_KEY, 'nord')
    expect(cachedThemeId()).toBe('nord')
  })

  it('is null when nothing is cached', () => {
    expect(cachedThemeId()).toBeNull()
  })
})

describe('useAppliedTheme', () => {
  it('does nothing while settings have not loaded — no data-theme written, nothing cached', () => {
    renderHook(() => useAppliedTheme())
    expect(document.documentElement.dataset.theme).toBeUndefined()
    expect(cachedThemeId()).toBeNull()
  })

  it('applies the loaded theme once settings arrive', () => {
    setChoice('nord')
    const { result } = renderHook(() => useAppliedTheme())
    expect(document.documentElement.dataset.theme).toBe('nord')
    expect(document.documentElement.style.getPropertyValue('--bg')).toBe(getTheme('nord').tokens['--bg'])
    expect(result.current.id).toBe('nord')
  })

  it('caches the applied id for the next reload', () => {
    setChoice('catppuccin-latte')
    renderHook(() => useAppliedTheme())
    expect(cachedThemeId()).toBe('catppuccin-latte')
  })

  it('follows a live change of the setting — the swatch click gets a live preview for free', () => {
    const { result } = renderHook(() => useAppliedTheme())
    expect(document.documentElement.dataset.theme).toBeUndefined()
    act(() => setChoice('gruvbox-dark'))
    expect(document.documentElement.dataset.theme).toBe('gruvbox-dark')
    expect(result.current.id).toBe('gruvbox-dark')
    expect(cachedThemeId()).toBe('gruvbox-dark')
  })

  it('an unknown id falls back to the default, but still writes it — settings HAS loaded here', () => {
    setChoice('not-a-real-theme')
    const { result } = renderHook(() => useAppliedTheme())
    expect(document.documentElement.dataset.theme).toBe(DEFAULT_THEME_ID)
    expect(result.current.id).toBe(DEFAULT_THEME_ID)
  })
})

// A light theme reloaded: the :root defaults are Tokyo Night (dark), so until JS applied the cached
// theme the first frame was dark — a flash. The resolved token map is cached, and a tiny script in
// index.html's <head> writes it (and data-theme / data-motion) before the first paint.
describe('the theme is on screen before the first paint', () => {
  const FS = 'node:fs'
  const readHtml = async () => {
    const { readFileSync } = (await import(/* @vite-ignore */ FS)) as { readFileSync: (p: string, enc: string) => string }
    const HERE = decodeURIComponent(import.meta.url.replace(/^file:\/\//, ''))
    return readFileSync(HERE.replace(/src\/themes\/useTheme\.test\.ts$/, 'index.html'), 'utf8')
  }
  /** The inline (no src) script in <head>. */
  const headScript = async () => {
    const html = await readHtml()
    const head = html.slice(0, html.indexOf('</head>'))
    const m = head.match(/<script>([\s\S]*?)<\/script>/)
    if (!m) throw new Error('index.html has no inline <head> script')
    return { code: m[1], html }
  }
  const root = document.documentElement
  const reset = () => {
    delete root.dataset.theme
    delete root.dataset.style
    delete root.dataset.motion
    root.removeAttribute('style')
  }
  afterEach(() => { reset(); vi.restoreAllMocks() })

  it('caches the resolved token map, not only the id', () => {
    setChoice('catppuccin-latte')
    renderHook(() => useAppliedTheme())
    const cached = JSON.parse(localStorage.getItem(THEME_TOKENS_CACHE_KEY) || 'null')
    const latte = getTheme('catppuccin-latte')
    expect(cached).toEqual({ id: 'catppuccin-latte', dark: false, style: 'sharp', tokens: latte.tokens })
  })

  it('the head script applies the cached tokens, data-theme and data-motion', async () => {
    setChoice('catppuccin-latte')
    renderHook(() => useAppliedTheme())
    localStorage.setItem(MOTION_CACHE_KEY, 'off')
    reset()
    const { code } = await headScript()
    new Function(code)()
    const latte = getTheme('catppuccin-latte')
    expect(root.dataset.theme).toBe('catppuccin-latte')
    expect(root.style.colorScheme).toBe('light')
    for (const [name, value] of Object.entries(latte.tokens)) expect(root.style.getPropertyValue(name)).toBe(value)
    expect(root.dataset.motion).toBe('off')
  })

  it('the head script lowers a cached full to reduced when the OS asks', async () => {
    localStorage.setItem(MOTION_CACHE_KEY, 'full')
    window.matchMedia = vi.fn((q: string) => ({ matches: q === '(prefers-reduced-motion: reduce)' })) as unknown as typeof window.matchMedia
    try {
      new Function((await headScript()).code)()
      expect(root.dataset.motion).toBe('reduced')
    } finally {
      delete (window as { matchMedia?: unknown }).matchMedia
    }
  })

  it('the head script does nothing harmful with nothing cached, or with storage that throws', async () => {
    const { code } = await headScript()
    new Function(code)()
    expect(root.dataset.theme).toBeUndefined()           // the :root defaults stand
    vi.spyOn(Storage.prototype, 'getItem').mockImplementation(() => { throw new Error('blocked') })
    expect(() => new Function(code)()).not.toThrow()
  })

  it('the head script runs before the app\'s module script', async () => {
    const { html } = await headScript()
    expect(html.indexOf('<script>')).toBeLessThan(html.indexOf('<script type="module"'))
  })
})
