import { describe, it, expect } from 'vitest'
import { splitFileRefs } from './fileRefs'

const refs = (s: string) => splitFileRefs(s).filter((p) => p.ref).map((p) => p.text)

describe('splitFileRefs — file:line references in prose', () => {
  it('finds a path with a line range', () => {
    expect(refs('Hele kæden (acme-render.js:16-56) kører.')).toEqual(['acme-render.js:16-56'])
  })

  it('finds a nested path and a line:column', () => {
    expect(refs('see src/lib/api.ts:120 and backend/glyph/agent/engine.py:6044:12')).toEqual(
      ['src/lib/api.ts:120', 'backend/glyph/agent/engine.py:6044:12'])
  })

  it('keeps the words around them, in order, losing nothing', () => {
    const s = 'a foo.py:3 b'
    expect(splitFileRefs(s).map((p) => p.text).join('')).toBe(s)
  })

  it('does not take an address with a port for a file', () => {
    expect(refs('open http://localhost:5173 or 10.0.0.4:22')).toEqual([])
  })

  it('does not take a time of day or a ratio', () => {
    expect(refs('at 12:30, 3:1 contrast')).toEqual([])
  })

  it('returns the text as one plain part when there is nothing to find', () => {
    expect(splitFileRefs('nothing here')).toEqual([{ text: 'nothing here', ref: false }])
  })
})
