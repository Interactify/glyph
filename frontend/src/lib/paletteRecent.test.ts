import { describe, it, expect, beforeEach, vi, afterEach } from 'vitest'
import { PALETTE_RECENT_KEY, RECENT_LIMIT, readRecent, rememberUse } from './paletteRecent'

describe('the palette remembers what was used last', () => {
  beforeEach(() => { localStorage.removeItem(PALETTE_RECENT_KEY) })
  afterEach(() => { vi.restoreAllMocks() })

  it('starts empty, so the default order stands', () => {
    expect(readRecent()).toEqual([])
  })

  it('puts the latest use first and keeps each id once', () => {
    rememberUse('settings')
    rememberUse('toggle-verify')
    expect(rememberUse('settings')).toEqual(['settings', 'toggle-verify'])
    expect(readRecent()).toEqual(['settings', 'toggle-verify'])
  })

  it(`keeps the last ${RECENT_LIMIT} and forgets the rest`, () => {
    expect(RECENT_LIMIT).toBe(8)
    for (let i = 0; i < 12; i++) rememberUse(`a${i}`)
    expect(readRecent()).toEqual(['a11', 'a10', 'a9', 'a8', 'a7', 'a6', 'a5', 'a4'])
  })

  it('treats anything but a list of ids as nothing stored', () => {
    localStorage.setItem(PALETTE_RECENT_KEY, '{not json')
    expect(readRecent()).toEqual([])
    localStorage.setItem(PALETTE_RECENT_KEY, JSON.stringify({ a: 1 }))
    expect(readRecent()).toEqual([])
    localStorage.setItem(PALETTE_RECENT_KEY, JSON.stringify(['ok', 3, null, 'fine']))
    expect(readRecent()).toEqual(['ok', 'fine'])
  })

  // Final review M17: "Approve all" flips its label and, turned on, approves every waiting prompt —
  // it must never be the first row a muscle-memory Enter takes.
  it('never remembers approve all, even if an older list holds it', () => {
    rememberUse('settings')
    expect(rememberUse('toggle-approve-all')).toEqual(['settings'])
    expect(readRecent()).toEqual(['settings'])
    localStorage.setItem(PALETTE_RECENT_KEY, JSON.stringify(['toggle-approve-all', 'settings']))
    expect(readRecent()).toEqual(['settings'])
  })

  // Private windows, blocked site data: the palette must still work, just without a memory.
  it('neither throws nor forgets within the page when storage is blocked', () => {
    vi.spyOn(Storage.prototype, 'getItem').mockImplementation(() => { throw new Error('blocked') })
    vi.spyOn(Storage.prototype, 'setItem').mockImplementation(() => { throw new Error('blocked') })
    expect(() => readRecent()).not.toThrow()
    expect(rememberUse('settings')[0]).toBe('settings')
    expect(rememberUse('toggle-verify').slice(0, 2)).toEqual(['toggle-verify', 'settings'])
    expect(readRecent().slice(0, 2)).toEqual(['toggle-verify', 'settings'])
  })
})
