// @vitest-environment jsdom
import { afterEach, describe, expect, it, vi } from 'vitest'
import { isMac, paletteChord, railChord } from './platform'

// The command palette's chord is ⌘K on a Mac and Ctrl K everywhere else (the handler accepts
// either — CommandPalette.tsx). One helper decides which to SHOW, so every label agrees.
const setPlatform = (platform: string, uaPlatform?: string) => {
  vi.spyOn(navigator, 'platform', 'get').mockReturnValue(platform)
  Object.defineProperty(navigator, 'userAgentData', {
    configurable: true, get: () => (uaPlatform === undefined ? undefined : { platform: uaPlatform }),
  })
}
afterEach(() => {
  vi.restoreAllMocks()
  delete (navigator as { userAgentData?: unknown }).userAgentData
})

describe('the palette chord', () => {
  it('is ⌘K on a Mac', () => {
    setPlatform('MacIntel')
    expect(isMac()).toBe(true)
    expect(paletteChord()).toBe('⌘K')
  })

  it('is Ctrl K on Windows and Linux', () => {
    setPlatform('Win32')
    expect(paletteChord()).toBe('Ctrl K')
    setPlatform('Linux x86_64')
    expect(paletteChord()).toBe('Ctrl K')
  })

  it('prefers userAgentData where the browser has it', () => {
    setPlatform('', 'macOS')
    expect(paletteChord()).toBe('⌘K')
    setPlatform('MacIntel', 'Windows')
    expect(paletteChord()).toBe('Ctrl K')
  })
})

// The activity rail's chord (⌘. / Ctrl .) is labelled by the same rule, so the palette row and the
// top bar's title never name a key the machine does not have.
describe('the rail chord', () => {
  it('is ⌘. on a Mac and Ctrl . elsewhere', () => {
    setPlatform('MacIntel')
    expect(railChord()).toBe('⌘.')
    setPlatform('Win32')
    expect(railChord()).toBe('Ctrl .')
  })
})
