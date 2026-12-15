import { describe, it, expect } from 'vitest'
import { toolIcon } from './toolIcon'

describe('toolIcon', () => {
  it('maps each tool to its icon', () => {
    expect(toolIcon('search')).toBe('globe')
    expect(toolIcon('shell')).toBe('terminal')
    expect(toolIcon('files')).toBe('file')
    expect(toolIcon('code_search')).toBe('code')
    expect(toolIcon('recall')).toBe('history')
    expect(toolIcon('checklist')).toBe('list')
    expect(toolIcon('plan')).toBe('list')
  })

  it('uses the browser sub-action when present, else a generic browser icon', () => {
    expect(toolIcon('browser', 'navigate')).toBe('globe')
    expect(toolIcon('browser', 'screenshot')).toBe('camera')
    expect(toolIcon('browser', 'read')).toBe('file')
    expect(toolIcon('browser')).toBe('window')
    expect(toolIcon('browser', 'weird')).toBe('window')
  })

  it('falls back to a dot for unknown / missing tools', () => {
    expect(toolIcon('mystery')).toBe('dot')
    expect(toolIcon()).toBe('dot')
  })
})
