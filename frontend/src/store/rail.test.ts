import { describe, it, expect, beforeEach, vi } from 'vitest'
import { RAIL_CACHE_KEY, readRailOpen, useRail } from './rail'

// The right-hand rail is hidden until asked for (redesign A2 Task 0). What it holds that needs the
// person must not hide in it, so a new prompt opens it — once per prompt, and a person who closes it
// again is left alone until the NEXT prompt arrives.
describe('the activity rail', () => {
  beforeEach(() => {
    try { localStorage.removeItem(RAIL_CACHE_KEY) } catch { /* no storage */ }
    useRail.setState({ open: false, seen: [] })
  })

  it('is closed when nothing was ever chosen', () => {
    expect(readRailOpen()).toBe(false)
  })

  it('remembers what the person chose, per viewer', () => {
    useRail.getState().toggle()
    expect(useRail.getState().open).toBe(true)
    expect(readRailOpen()).toBe(true)
    useRail.getState().toggle()
    expect(useRail.getState().open).toBe(false)
    expect(readRailOpen()).toBe(false)
  })

  /** A matchMedia that answers `wide` for the md query, restored after each test that uses it. */
  const stubWidth = (wide: boolean) => {
    const had = window.matchMedia
    window.matchMedia = ((q: string) => ({ matches: q === '(min-width: 768px)' ? wide : false, media: q,
      addEventListener() {}, removeEventListener() {} })) as unknown as typeof window.matchMedia
    return () => { window.matchMedia = had }
  }

  it('starts where the person left it on the next load, from md up', async () => {
    const restore = stubWidth(true)
    localStorage.setItem(RAIL_CACHE_KEY, 'open')
    vi.resetModules()
    const fresh = await import('./rail')
    expect(fresh.useRail.getState().open).toBe(true)
    restore()
  })

  // Final review I5: under md the rail is a full-screen drawer. "Open" remembered on a desktop in the
  // same browser profile must not cover a phone's conversation on load.
  it('never restores open under md, whatever was remembered', async () => {
    const restore = stubWidth(false)
    localStorage.setItem(RAIL_CACHE_KEY, 'open')
    vi.resetModules()
    const fresh = await import('./rail')
    expect(fresh.useRail.getState().open).toBe(false)
    expect(fresh.readRailOpen()).toBe(true)          // the choice is kept for the desktop
    fresh.useRail.getState().notice(['approval:a1'])  // and a prompt still opens it on a phone
    expect(fresh.useRail.getState().open).toBe(true)
    restore()
  })

  it('stays closed, and does not throw, where storage is blocked', () => {
    const get = vi.spyOn(Storage.prototype, 'getItem').mockImplementation(() => { throw new Error('blocked') })
    const set = vi.spyOn(Storage.prototype, 'setItem').mockImplementation(() => { throw new Error('blocked') })
    expect(readRailOpen()).toBe(false)
    expect(() => useRail.getState().toggle()).not.toThrow()
    expect(useRail.getState().open).toBe(true)
    get.mockRestore(); set.mockRestore()
  })

  it('opens by itself for a prompt it has not seen', () => {
    useRail.getState().notice(['approval:a1'])
    expect(useRail.getState().open).toBe(true)
  })

  it('opening for a prompt is not the person\'s choice, so it is not remembered', () => {
    useRail.getState().notice(['approval:a1'])
    expect(readRailOpen()).toBe(false)
  })

  it('respects being closed again until a NEW prompt arrives', () => {
    useRail.getState().notice(['approval:a1'])
    useRail.getState().setOpen(false)
    useRail.getState().notice(['approval:a1'])                  // the same prompt, seen again
    expect(useRail.getState().open).toBe(false)
    useRail.getState().notice([])                               // it was answered
    useRail.getState().notice(['approval:a1', 'password:p1'])   // a new one
    expect(useRail.getState().open).toBe(true)
  })

  it('does not re-open for a prompt that went and came back under the same id', () => {
    useRail.getState().notice(['approval:a1'])
    useRail.getState().setOpen(false)
    useRail.getState().notice([])
    useRail.getState().notice(['approval:a1'])
    expect(useRail.getState().open).toBe(false)
  })
})
