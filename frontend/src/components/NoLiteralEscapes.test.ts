/**
 * An escape sequence is only an escape inside a JS string. In JSX TEXT it is six literal characters.
 *
 * Two shipped: "Opening…" sat on screen while a sub-agent's thread loaded, and
 * "thinking · …" under a working one. Both had tests, and both tests passed — because they looked
 * for "Opening" and "thinking", and the literal backslash came after. A test that matches a prefix
 * cannot see what follows it, so this reads the source instead.
 *
 * import.meta.glob rather than node:fs — this project's tsconfig is a browser one, and a test that
 * reaches for Node types passes under vitest and then breaks `npm run build`.
 */
import { it, expect } from 'vitest'

const SOURCES = import.meta.glob('../**/*.tsx', { query: '?raw', import: 'default', eager: true }) as
  Record<string, string>

it('no component renders an escape sequence as literal text', () => {
  const offenders: string[] = []
  for (const [file, text] of Object.entries(SOURCES)) {
    if (file.includes('.test.')) continue
    text.split('\n').forEach((line: string, i: number) => {
      if (/>([^<{"`']*\\u[0-9a-fA-F]{4}[^<{"`']*)(<|\{)/.test(line)) {
        offenders.push(`${file}:${i + 1}  ${line.trim()}`)
      }
    })
  }
  expect(Object.keys(SOURCES).length).toBeGreaterThan(20)     // it really read the components
  expect(offenders, offenders.join('\n')).toEqual([])
})
