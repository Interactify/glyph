/**
 * Motion only through the g-* classes, and round only for a status dot (spec §1.3, §2; final review
 * M4, M5). A Tailwind `transition`, `duration-*` or `animate-bounce` is neither stepped nor named in
 * motion.css, and a `rounded-full` badge is the pill shape Terminal Night dropped. Read from source,
 * so a new one fails here rather than in a visual pass. `animate-spin` stays: a busy spinner is state.
 */
import { it, expect } from 'vitest'

const SOURCES = import.meta.glob('../**/*.tsx', { query: '?raw', import: 'default', eager: true }) as
  Record<string, string>

/** Round is allowed for a status dot only: a small square box with no text in it. */
const STATUS_DOT = /\bh-2 w-2 shrink-0 rounded-full\b/

it('no component moves outside the g-* classes', () => {
  const offenders: string[] = []
  for (const [file, text] of Object.entries(SOURCES)) {
    if (file.includes('.test.')) continue
    text.split('\n').forEach((line, i) => {
      if (/(?:["'`\s])(transition(?:-[a-z]+)?|duration-\d+|animate-(?:bounce|pulse|ping))(?=["'`\s])/.test(line)) {
        offenders.push(`${file}:${i + 1}  ${line.trim()}`)
      }
    })
  }
  expect(Object.keys(SOURCES).length).toBeGreaterThan(20)
  expect(offenders, offenders.join('\n')).toEqual([])
})

it('nothing is round but a status dot', () => {
  const offenders: string[] = []
  for (const [file, text] of Object.entries(SOURCES)) {
    if (file.includes('.test.')) continue
    text.split('\n').forEach((line, i) => {
      if (/\brounded-full\b/.test(line) && !STATUS_DOT.test(line)) offenders.push(`${file}:${i + 1}  ${line.trim()}`)
    })
  }
  expect(offenders, offenders.join('\n')).toEqual([])
})
