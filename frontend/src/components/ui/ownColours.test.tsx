// @vitest-environment jsdom
//
// A primitive owns its colours. Two arbitrary Tailwind utilities for the same property are emitted in
// Tailwind's own order (by name), not the class string's, so a caller that appends `bg-…` to a row
// that already sets `bg-[var(--panel)]` wins or loses by accident. That is how every unread Inbox row
// came to look read (final review I1): `bg-[var(--panel)]` sorts after `bg-[var(--accent-soft)]`.
// A caller picks a colour through the primitive's prop or variant; this file holds both halves.
import { describe, it, expect, vi, beforeEach } from 'vitest'
import { act, render } from '@testing-library/react'
import { api } from '../../lib/api'
import { useProjects } from '../../store/projects'
import { InboxPanel } from '../InboxPanel'
import { Card, CARD_ROW, ROW, rowClass } from './index'
vi.mock('../../lib/api')

const classes = (el: Element) => (el.className as string).split(/\s+/).filter(Boolean)
const settle = () => act(async () => { await new Promise((r) => setTimeout(r, 0)) })

describe('the Inbox row', () => {
  beforeEach(() => {
    vi.resetAllMocks()
    useProjects.setState({ projects: [{ id: 'p1', name: 'Proj', role: '' }] as never, selectedId: 'p1' })
    const base = { kind: 'escalation', body: '', created_at: '', session_id: 's1', project_id: 'p1', source: '' }
    vi.mocked(api.getNotifications).mockResolvedValue({
      items: [{ ...base, id: 'new', title: 'Needs you', read: 0 }, { ...base, id: 'old', title: 'Seen', read: 1 }],
      unread: 1,
    } as never)
  })

  it('draws an unread notification on the accent surface, and ONLY that one', async () => {
    render(<InboxPanel onOpenSession={() => {}} />)
    await settle()
    const unread = document.querySelector('[data-inbox-row="new"]')!
    const read = document.querySelector('[data-inbox-row="old"]')!
    expect(classes(unread)).toContain('bg-[var(--accent-soft)]')
    expect(classes(unread)).not.toContain('bg-[var(--panel)]')
    expect(classes(read)).toContain('bg-[var(--panel)]')
    expect(classes(read)).not.toContain('bg-[var(--accent-soft)]')
  })
})

describe('one utility per property', () => {
  const bgs = (c: string) => c.split(/\s+/).filter((x) => /^bg-/.test(x))
  const borders = (c: string) => c.split(/\s+/).filter((x) => /^border-\[/.test(x))

  it('a row names exactly one surface and one border colour in each tone', () => {
    for (const tone of ['default', 'unread'] as const) {
      for (const nudge of [true, false]) {
        const c = rowClass({ tone, nudge })
        expect(bgs(c), `${tone}/${nudge}`).toHaveLength(1)
        expect(borders(c), `${tone}/${nudge}`).toHaveLength(1)
      }
    }
    expect(ROW.split(' ')).toContain('g-row')
    expect(CARD_ROW.split(' ')).not.toContain('g-row')
  })

  it('a selected card swaps its border instead of stacking a second one', () => {
    const { container } = render(<Card selected>x</Card>)
    const c = (container.firstChild as Element).className as string
    expect(borders(c)).toEqual(['border-[var(--accent)]'])
    expect(c).not.toMatch(/!/)
  })
})

// The source half: no caller hands a primitive a colour utility the primitive already sets for the
// same state. `owns` lists, per primitive, the state-prefixed properties its own classes set.
const SOURCES = import.meta.glob('../**/*.tsx', { query: '?raw', import: 'default', eager: true }) as
  Record<string, string>

type Prop = 'bg' | 'text' | 'border'
const OWNS: Record<string, string[]> = {
  Button: ['bg', 'text', 'border', 'hover:bg', 'hover:text', 'hover:border'],
  Pill: ['bg', 'text', 'border', 'hover:text'],
  Card: ['bg', 'border'],
  Input: ['bg', 'text', 'border', 'focus:border', 'placeholder:text'],
  Textarea: ['bg', 'text', 'border', 'focus:border', 'placeholder:text'],
  Select: ['bg', 'text', 'border', 'focus:border', 'placeholder:text'],
  INPUT: ['bg', 'text', 'border', 'focus:border', 'placeholder:text'],
  ROW: ['bg', 'border', 'hover:border'],
  CARD_ROW: ['bg', 'border', 'hover:border'],
  CARD: ['bg', 'border'],
}
const COLOUR = /(?:^|[\s`'"{:])((?:[a-z-]+:)?)(bg|text|border)-(\[var\(--[a-z0-9-]+\)\]|transparent|white|black|current)(!?)(?=[\s`'"}]|$)/g

function conflicts(owner: string, cls: string): string[] {
  const out: string[] = []
  for (const m of cls.matchAll(COLOUR)) {
    const key = `${m[1]}${m[2] as Prop}`
    if (OWNS[owner].includes(key) || m[4] === '!') out.push(m[0].trim())
  }
  return out
}

/** The opening tag starting at `from`, skipping strings, `{…}` and `//` comments. */
function openingTag(src: string, from: number): string {
  let depth = 0
  for (let i = from; i < src.length; i++) {
    const c = src[i]
    if (c === '/' && src[i + 1] === '/') { i = src.indexOf('\n', i); continue }
    if (c === '"' || c === "'" || c === '`') { const j = src.indexOf(c, i + 1); if (j > 0) i = j; continue }
    if (c === '{') depth++
    else if (c === '}') depth--
    else if (c === '>' && depth === 0 && src[i - 1] !== '=') return src.slice(from, i)
  }
  return ''
}

it('no caller overrides a colour its primitive already sets', () => {
  const offenders: string[] = []
  for (const [file, src] of Object.entries(SOURCES)) {
    if (file.includes('.test.') || file.includes('/ui/')) continue
    const line = (at: number) => src.slice(0, at).split('\n').length
    for (const m of src.matchAll(/<(Button|Pill|Card|Input|Textarea|Select)\b/g)) {
      const tag = openingTag(src, m.index!)
      const cls = tag.match(/className=(\{`[^`]*`\}|"[^"]*"|\{'[^']*'\})/)?.[1] ?? ''
      for (const c of conflicts(m[1], cls)) offenders.push(`${file}:${line(m.index!)} <${m[1]}> ${c}`)
    }
    for (const m of src.matchAll(/\$\{(INPUT|ROW|CARD_ROW|CARD)\}([^`]*)`/g)) {
      for (const c of conflicts(m[1], m[2])) offenders.push(`${file}:${line(m.index!)} \${${m[1]}} ${c}`)
    }
  }
  expect(Object.keys(SOURCES).length).toBeGreaterThan(20)
  expect(offenders, offenders.join('\n')).toEqual([])
})

// g-row is for one-line list rows (final review M3). A card holds buttons: nudging it moves them
// under the pointer, and its hover transform makes a stacking context that traps an open RowMenu.
it('no <Card> nudges on hover', () => {
  const offenders: string[] = []
  for (const [file, src] of Object.entries(SOURCES)) {
    if (file.includes('.test.')) continue
    for (const m of src.matchAll(/<Card\b/g)) {
      if (/\bg-row\b/.test(openingTag(src, m.index!))) offenders.push(`${file}:${src.slice(0, m.index).split('\n').length}`)
    }
  }
  expect(offenders, offenders.join('\n')).toEqual([])
})
