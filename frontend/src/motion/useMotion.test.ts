import { describe, it, expect, beforeEach, afterEach, vi } from 'vitest'
import { renderHook, act } from '@testing-library/react'

vi.mock('../lib/api', () => ({ api: {} }))

import { useSettings } from '../store/settings'
import { resolveMotion, useMotion, REDUCED_MOTION_QUERY, applyInitialMotion, cachedMotion, MOTION_CACHE_KEY } from './useMotion'

// jsdom has no matchMedia: every test states what the OS asks for, and can flip it live.
let osReduced = false
let listeners: Array<(e: { matches: boolean }) => void> = []
function stubMatchMedia() {
  window.matchMedia = vi.fn((query: string) => ({
    get matches() { return query === REDUCED_MOTION_QUERY && osReduced },
    media: query,
    onchange: null,
    addEventListener: (_: string, fn: (e: { matches: boolean }) => void) => { listeners.push(fn) },
    removeEventListener: (_: string, fn: (e: { matches: boolean }) => void) => { listeners = listeners.filter((l) => l !== fn) },
    addListener: vi.fn(), removeListener: vi.fn(), dispatchEvent: vi.fn(),
  })) as unknown as typeof window.matchMedia
}

const setChoice = (ui_motion: 'full' | 'reduced' | 'off' | undefined) =>
  useSettings.setState((s) => ({ settings: { ...s.settings, ui_motion } }))

beforeEach(() => {
  osReduced = false
  listeners = []
  stubMatchMedia()
  setChoice(undefined)
  delete document.documentElement.dataset.motion
  localStorage.clear()
})
afterEach(() => {
  delete (window as { matchMedia?: unknown }).matchMedia
})

describe('resolveMotion', () => {
  it('the choice stands when the OS asks for nothing', () => {
    expect(resolveMotion('full', false)).toBe('full')
    expect(resolveMotion('reduced', false)).toBe('reduced')
    expect(resolveMotion('off', false)).toBe('off')
  })
  it('an OS asking for reduced motion lowers full to reduced, never raises off', () => {
    expect(resolveMotion('full', true)).toBe('reduced')
    expect(resolveMotion('reduced', true)).toBe('reduced')
    expect(resolveMotion('off', true)).toBe('off')
  })
  it('an unknown or missing choice (a setting not saved yet) reads as full', () => {
    expect(resolveMotion(undefined, false)).toBe('full')
    expect(resolveMotion('wild', false)).toBe('full')
  })
})

describe('useMotion', () => {
  it('prefers-reduced-motion → reduced, written on <html>', () => {
    osReduced = true
    setChoice('full')
    const { result } = renderHook(() => useMotion())
    expect(result.current).toBe('reduced')
    expect(document.documentElement.dataset.motion).toBe('reduced')
  })

  it('the Settings choice off → off, written on <html>', () => {
    setChoice('off')
    const { result } = renderHook(() => useMotion())
    expect(result.current).toBe('off')
    expect(document.documentElement.dataset.motion).toBe('off')
  })

  it('a saved full is full', () => {
    setChoice('full')
    const { result } = renderHook(() => useMotion())
    expect(result.current).toBe('full')
    expect(document.documentElement.dataset.motion).toBe('full')
  })

  // main.tsx applied the cached (or the OS's) level before the first paint. Until Settings has
  // loaded, the hook has nothing better — writing "full" here would undo a reduced/off choice for
  // the moment before the real value arrives, which is exactly the flash of motion to avoid.
  it('does nothing while Settings has not loaded — it never resets <html> to full', () => {
    document.documentElement.dataset.motion = 'off'
    renderHook(() => useMotion())
    expect(document.documentElement.dataset.motion).toBe('off')
    expect(cachedMotion()).toBeNull()
  })

  it('caches the loaded choice (not the OS-lowered level) for the next load', () => {
    osReduced = true
    setChoice('full')
    renderHook(() => useMotion())
    expect(document.documentElement.dataset.motion).toBe('reduced')
    expect(localStorage.getItem(MOTION_CACHE_KEY)).toBe('full')
    act(() => setChoice('off'))
    expect(cachedMotion()).toBe('off')
  })

  it('follows a change of the setting and of the OS preference live', () => {
    setChoice('full')
    const { result } = renderHook(() => useMotion())
    act(() => setChoice('off'))
    expect(document.documentElement.dataset.motion).toBe('off')
    act(() => setChoice('full'))
    expect(result.current).toBe('full')
    act(() => { osReduced = true; listeners.forEach((l) => l({ matches: true })) })
    expect(result.current).toBe('reduced')
    expect(document.documentElement.dataset.motion).toBe('reduced')
  })

  it('stops listening to the OS on unmount', () => {
    setChoice('full')
    const { unmount } = renderHook(() => useMotion())
    expect(listeners).toHaveLength(1)
    unmount()
    expect(listeners).toHaveLength(0)
  })

  it('works where matchMedia does not exist', () => {
    delete (window as { matchMedia?: unknown }).matchMedia
    const { result } = renderHook(() => useMotion())
    expect(result.current).toBe('full')
  })
})

// Before React renders (main.tsx): the level is on <html> from the first frame, so a boot entrance
// or the pixel field never plays for someone who chose reduced or off.
describe('applyInitialMotion', () => {
  it('uses the cached choice', () => {
    localStorage.setItem(MOTION_CACHE_KEY, 'off')
    expect(applyInitialMotion()).toBe('off')
    expect(document.documentElement.dataset.motion).toBe('off')
  })

  it('lowers a cached full when the OS asks for reduced motion', () => {
    localStorage.setItem(MOTION_CACHE_KEY, 'full')
    osReduced = true
    expect(applyInitialMotion()).toBe('reduced')
  })

  it('with nothing cached, follows the OS', () => {
    osReduced = true
    expect(applyInitialMotion()).toBe('reduced')
    osReduced = false
    expect(applyInitialMotion()).toBe('full')
  })

  it('ignores a cached value that is not a level, and survives storage that throws', () => {
    localStorage.setItem(MOTION_CACHE_KEY, 'turbo')
    expect(applyInitialMotion()).toBe('full')
    const get = vi.spyOn(Storage.prototype, 'getItem').mockImplementation(() => { throw new Error('blocked') })
    try {
      expect(cachedMotion()).toBeNull()
      expect(applyInitialMotion()).toBe('full')
    } finally {
      get.mockRestore()
    }
  })

  it('main.tsx applies it before the tree renders', async () => {
    const FS = 'node:fs'
    const { readFileSync } = (await import(/* @vite-ignore */ FS)) as { readFileSync: (p: string, enc: string) => string }
    const HERE = decodeURIComponent(import.meta.url.replace(/^file:\/\//, ''))
    const main = readFileSync(HERE.replace(/motion\/useMotion\.test\.ts$/, 'main.tsx'), 'utf8')
    const call = main.indexOf('applyInitialMotion()')
    expect(call).toBeGreaterThan(-1)
    expect(call).toBeLessThan(main.indexOf('createRoot('))
  })
})
