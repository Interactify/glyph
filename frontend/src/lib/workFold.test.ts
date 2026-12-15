import { describe, it, expect } from 'vitest'
import type { Message } from '../store/sessionState'
import { foldWork, groupBursts, spanMs, type Burst, type WorkFold } from './workFold'

let n = 0
const r = (role: Message['role'], extra: Partial<Message> = {}): Message =>
  ({ id: `m${++n}`, role, content: role === 'subagent' ? 'a sub-agent' : `${role} ${n}`, at: n * 1000, ...extra })
const tool = (t = 'shell', extra: Partial<Message> = {}) => r('tool', { tool: t, status: 'done', ms: 100, ...extra })
const kinds = (rows: Message[]) => foldWork(rows).map((i) => i.kind)

describe('foldWork', () => {
  it('folds an answered chunk into one work line; non-work rows keep their order after it', () => {
    const sub = r('subagent', { status: 'done' })
    const answer = r('assistant')
    const items = foldWork([r('user'), r('thought'), tool(), tool(), sub, r('thought'), answer])
    expect(items.map((i) => i.kind)).toEqual(['message', 'work', 'message', 'message'])
    const w = items[1] as WorkFold
    expect(w.steps).toBe(2)
    expect(w.notes).toBe(2)
    expect(items[2]).toMatchObject({ kind: 'message', m: sub })
    expect(items[3]).toMatchObject({ kind: 'message', m: answer })
  })

  it('leaves an unanswered tail open, with its tools grouped into a burst', () => {
    const items = foldWork([r('user'), r('thought'), tool(), tool(), tool()])
    expect(items.map((i) => i.kind)).toEqual(['message', 'message', 'burst'])
    expect((items[2] as Burst).rows).toHaveLength(3)
  })

  it('a single tool is not a burst', () => {
    expect(kinds([r('user'), tool(), r('thought'), tool()])).not.toContain('burst')
  })

  it('an intermediate answer closes its own chunk', () => {
    const items = foldWork([r('user'), tool(), tool(), r('assistant'), tool(), tool(), r('assistant')])
    expect(items.filter((i) => i.kind === 'work')).toHaveLength(2)
    expect(items.filter((i) => i.kind === 'message' && i.m.role === 'assistant')).toHaveLength(2)
  })

  it('a new user message starts a new turn: work before it without an answer stays open', () => {
    expect(kinds([r('user'), tool(), tool(), r('user'), r('assistant')])).toEqual(['message', 'burst', 'message', 'message'])
  })

  it('counts tools most frequent first and counts failures', () => {
    const b = groupBursts([tool('shell'), tool('files', { status: 'error' }), tool('shell'), tool('code_search'), tool('shell')])[0] as Burst
    expect(b.counts).toEqual([['shell', 3], ['files', 1], ['code_search', 1]])
    expect(b.failed).toBe(1)
  })

  it('names at most four tools', () => {
    const b = groupBursts(['a', 'b', 'c', 'd', 'e'].map((t) => tool(t)))[0] as Burst
    expect(b.counts).toHaveLength(4)
  })

  it('a burst still working names its running row', () => {
    const live = tool('shell', { status: 'running', ms: undefined })
    const b = groupBursts([tool(), live])[0] as Burst
    expect(b.running).toEqual([live])
  })

  it('a growing burst keeps its key', () => {
    const rows = [r('user'), tool(), tool(), tool(), tool()]
    const key = (xs: Message[]) => foldWork(xs).find((i) => i.kind === 'burst')!.key
    expect(key(rows.slice(0, 3))).toBe(key(rows))
  })

  it('a fold takes its first work row as its key', () => {
    const first = r('thought')
    const items = foldWork([r('user'), first, tool(), r('assistant')])
    expect(items[1].key).toBe(`work:${first.id}`)
  })

  it('nothing to fold', () => {
    expect(kinds([r('user'), r('assistant')])).toEqual(['message', 'message'])
  })
})

describe('spanMs', () => {
  it('is first start to last end', () => {
    expect(spanMs([r('tool', { at: 1000, ms: 500 }), r('tool', { at: 4000, ms: 2000 })])).toBe(5000)
  })
  it('is unknown without times', () => {
    expect(spanMs([r('tool', { at: undefined })])).toBeUndefined()
  })
})

describe('a fold must save something', () => {
  it('one step before an answer stays itself — "Worked · 1 step" would only hide the command', () => {
    expect(kinds([r('user'), tool(), r('assistant')])).toEqual(['message', 'message', 'message'])
  })
})

describe('how long the work took', () => {
  it('is from what started the chunk to the answer that closed it — not just the steps\' own span', () => {
    const items = foldWork([r('user', { at: 1000 }), tool('shell', { at: 2000, ms: 10 }), tool('shell', { at: 2040, ms: 8 }),
                            r('assistant', { at: 21000 })])
    expect((items[1] as WorkFold).ms).toBe(20000)
  })
  it('a chunk after an earlier answer counts from that answer', () => {
    const items = foldWork([r('user', { at: 1000 }), tool('shell', { at: 1500 }), tool('shell', { at: 1600 }),
                            r('assistant', { at: 5000 }), tool('shell', { at: 6000 }), tool('shell', { at: 6100 }),
                            r('assistant', { at: 9000 })])
    expect(items.filter((i) => i.kind === 'work').map((w) => (w as WorkFold).ms)).toEqual([4000, 4000])
  })
  it('without the times it says the steps\' own span', () => {
    const items = foldWork([r('user', { at: undefined }), tool('shell', { at: 2000, ms: 500 }), tool('shell', { at: 3000, ms: 500 }),
                            r('assistant', { at: undefined })])
    expect((items[1] as WorkFold).ms).toBe(1500)
  })
})
