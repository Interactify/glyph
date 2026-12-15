import { describe, expect, it } from 'vitest'
import { EMPTY_SLICE, applyJoin, applyStamped, alreadyApplied, type Slice } from './sessionState'
import type { JoinSnapshot } from '../lib/api'

const E = 'epochA'
const tok = (seq: number, delta: string, seq_first = seq) =>
  ({ type: 'assistant_token', delta, delegation_id: null, session_id: 's1', seq, seq_first, epoch: E }) as const
const snap = (over: Partial<JoinSnapshot['live']> = {}, timeline: JoinSnapshot['timeline'] = []): JoinSnapshot =>
  ({ timeline, live: { running: true, epoch: E, seq: 0, persisted_upto: 0, truncated: false, tail: [], ...over } })

describe('stamped events', () => {
  it('applies an event once', () => {
    let s: Slice = { ...EMPTY_SLICE }
    s = applyStamped(s, tok(1, 'Hej'))
    s = applyStamped(s, tok(1, 'Hej'))
    expect(s.draft).toBe('Hej')
    expect(s.lastSeq).toBe(1)
  })

  it('a new epoch is never de-duplicated against the old one', () => {
    const s: Slice = { ...EMPTY_SLICE, epoch: 'old', lastSeq: 50 }
    expect(alreadyApplied(s, { ...tok(3, 'x'), epoch: 'new' })).toBe(false)
  })

  it('an unstamped event is always applied', () => {
    const s: Slice = { ...EMPTY_SLICE, epoch: E, lastSeq: 9 }
    expect(alreadyApplied(s, { type: 'assistant_token', delta: 'x', session_id: 's1' } as any)).toBe(false)
  })
})

describe('applyJoin', () => {
  it('a fresh screen gets the timeline and then the unwritten tail', () => {
    const j = snap({ seq: 3, tail: [tok(3, 'Hallo', 2)] },
      [{ kind: 'message', role: 'user', content: 'hej', at: '2026-10-08 10:00:00', seq: 1 }])
    const s = applyJoin({ ...EMPTY_SLICE }, j)
    expect(s.messages.map((m) => m.content)).toEqual(['hej'])
    expect(s.draft).toBe('Hallo')
    expect(s.running).toBe(true)
    expect(s.lastSeq).toBe(3)
    expect(s.loaded).toBe(true)
  })

  it('events that raced the read are applied after the tail, once', () => {
    const held = [tok(3, 'lo'), tok(4, ' du')]           // 3 is also in the tail; 4 is newer
    const s0: Slice = { ...EMPTY_SLICE, joinBuffer: held }
    const s = applyJoin(s0, snap({ seq: 3, tail: [tok(3, 'Hallo', 2)] }))
    expect(s.draft).toBe('Hallo du')
    expect(s.joinBuffer).toBeNull()
  })

  it('a screen that saw everything only takes what is new', () => {
    const s0: Slice = { ...EMPTY_SLICE, loaded: true, epoch: E, lastSeq: 5, draft: 'abc' }
    const s = applyJoin(s0, snap({ seq: 6, persisted_upto: 2, tail: [tok(4, 'b', 4), tok(6, 'd', 6)] }))
    expect(s.draft).toBe('abcd')
  })

  it('rebuilds when the server wrote past what this tab saw', () => {
    const s0: Slice = { ...EMPTY_SLICE, loaded: true, epoch: E, lastSeq: 2, draft: 'stale' }
    const j = snap({ seq: 9, persisted_upto: 8, tail: [tok(9, 'ny')] },
      [{ kind: 'message', role: 'assistant', content: 'skrevet', at: '2026-10-08 10:00:00', seq: 1 }])
    const s = applyJoin(s0, j)
    expect(s.messages.map((m) => m.content)).toEqual(['skrevet'])
    expect(s.draft).toBe('ny')
  })

  it('rebuilds when a folded tail entry straddles what this tab saw', () => {
    const s0: Slice = { ...EMPTY_SLICE, loaded: true, epoch: E, lastSeq: 4, draft: 'Hal' }
    const s = applyJoin(s0, snap({ seq: 6, tail: [tok(6, 'Hallo', 3)] }))
    expect(s.draft).toBe('Hallo')
  })

  it('rebuilds after a restart', () => {
    const s0: Slice = { ...EMPTY_SLICE, loaded: true, epoch: 'before', lastSeq: 400, draft: 'old' }
    const s = applyJoin(s0, snap({ seq: 1, tail: [tok(1, 'new')] }))
    expect(s.draft).toBe('new')
    expect(s.epoch).toBe(E)
  })

  it('says so when the tail was truncated', () => {
    const s = applyJoin({ ...EMPTY_SLICE }, snap({ truncated: true, seq: 1, tail: [tok(1, 'x')] }))
    expect(s.messages.some((m) => m.role === 'note' && /earlier steps/i.test(m.content))).toBe(true)
  })

  it('a session that is not running is just its timeline', () => {
    const j = snap({ running: false, seq: 7, persisted_upto: 7 },
      [{ kind: 'message', role: 'assistant', content: 'færdig', at: '2026-10-08 10:00:00', seq: 1 }])
    const s = applyJoin({ ...EMPTY_SLICE, running: false }, j)
    expect(s.messages.map((m) => m.content)).toEqual(['færdig'])
    expect(s.draft).toBe('')
  })

  it('a delegation written before its start event is one row, not two', () => {
    const j = snap({ seq: 2, tail: [{ type: 'delegation_started', id: 'd1', task: 'x', session_id: 's1',
                                      seq: 2, seq_first: 2, epoch: E } as any] },
      [{ kind: 'delegation', id: 'd1', title: 'x', status: 'running', at: '2026-10-08 10:00:00' }])
    const s = applyJoin({ ...EMPTY_SLICE }, j)
    const rows = s.messages.filter((m) => m.role === 'subagent')
    expect(rows).toHaveLength(1)
    expect(rows[0].refId).toBe('d1')
    expect(rows[0].status).toBe('running')
    expect(s.subagentTask?.d1).toBe('x')
  })

  it('a start event does not drag a landing row back to running', () => {
    const j = snap({ seq: 2, tail: [{ type: 'delegation_started', id: 'd1', task: 'x', session_id: 's1',
                                      seq: 2, seq_first: 2, epoch: E } as any] },
      [{ kind: 'delegation', id: 'd1', title: 'x', status: 'landing', at: '2026-10-08 10:00:00' }])
    const s = applyJoin({ ...EMPTY_SLICE }, j)
    expect(s.messages.filter((m) => m.role === 'subagent').map((m) => m.status)).toEqual(['landing'])
  })

  it('a run that ended while the tab was away does not stay running', () => {
    const s0: Slice = { ...EMPTY_SLICE, loaded: true, epoch: E, lastSeq: 2, running: true,
                        workingSince: 123, currentTask: 'x', operating: 'Notes' }
    const s = applyJoin(s0, snap({ running: false, seq: 9, persisted_upto: 9 },
      [{ kind: 'message', role: 'assistant', content: 'færdig', at: '2026-10-08 10:00:00', seq: 1 }]))
    expect(s.running).toBe(false)
    expect(s.workingSince).toBe(0)
    expect(s.operating).toBe('')
  })

  it('a start event keeps the start time the timeline gave the row', () => {
    const j = snap({ seq: 2, tail: [{ type: 'delegation_started', id: 'd1', task: 'x', session_id: 's1',
                                      seq: 2, seq_first: 2, epoch: E } as any] },
      [{ kind: 'delegation', id: 'd1', title: 'x', status: 'running', at: '2026-10-08 10:00:00' }])
    const s = applyJoin({ ...EMPTY_SLICE }, j)
    expect(s.subagentStart?.d1).toBe(Date.parse('2026-10-08T10:00:00Z'))
  })
})

describe('clicking back to a session that is streaming (final review I3)', () => {
  const start = (seq: number, id: string, tool = 'shell') =>
    ({ type: 'tool_call_start', id, tool, args_raw: '{}', delegation_id: null, session_id: 's1', seq, seq_first: seq, epoch: E }) as any
  const live = (s: Slice, events: any[]) => events.reduce((acc, e) => applyStamped(acc, e), s)

  it('carries on mid-fold: what it holds stays, the meters are not counted twice', () => {
    let s0: Slice = live({ ...EMPTY_SLICE, loaded: true }, [
      { type: 'token_usage', prompt: 100, completion: 10, session_id: 's1', seq: 1, seq_first: 1, epoch: E },
      tok(2, 'Ha'), tok(3, 'l'),
    ])
    s0 = { ...s0, files: [{ path: 'a.ts' } as any], messages: [...s0.messages, { id: 'n', role: 'note', content: 'mine' }] }
    const tail = [{ type: 'token_usage', prompt: 100, completion: 10, session_id: 's1', seq: 1, seq_first: 1, epoch: E } as any,
                  tok(5, 'Hallo', 2)]
    const s = applyJoin(s0, snap({ seq: 5, tail }))
    expect(s.draft).toBe('Hallo')
    expect(s.files).toHaveLength(1)
    expect(s.messages.map((m) => m.content)).toEqual(['mine'])
    expect(s.tokensIn).toBe(100)
  })

  it('carries on through a step: the thought before it is not glued to the text after it', () => {
    const s0: Slice = live({ ...EMPTY_SLICE, loaded: true }, [tok(1, 'think'), start(2, 't1'), tok(3, 'ne')])
    const s = applyJoin(s0, snap({ seq: 4, tail: [tok(1, 'think'), start(2, 't1'), tok(4, 'next', 3)] }))
    expect(s.draft).toBe('next')
    expect(s.messages.filter((m) => m.role === 'tool')).toHaveLength(1)
    expect(s.messages.filter((m) => m.role === 'thought').map((m) => m.content)).toEqual(['think'])
  })

  it('a real rebuild keeps the rows only this screen has, and counts a spend once', () => {
    let s0: Slice = live({ ...EMPTY_SLICE, loaded: true }, [
      { type: 'token_usage', prompt: 100, completion: 10, session_id: 's1', seq: 1, seq_first: 1, epoch: E },
    ])
    s0 = { ...s0, messages: [{ id: 'u', role: 'user', content: 'hej' }, { id: 'n', role: 'note', content: 'mine' }] }
    const tail = [{ type: 'token_usage', prompt: 100, completion: 10, session_id: 's1', seq: 1, seq_first: 1, epoch: E } as any,
                  { type: 'token_usage', prompt: 7, completion: 1, session_id: 's1', seq: 9, seq_first: 9, epoch: E } as any]
    const j = snap({ seq: 9, persisted_upto: 8, tail },
      [{ kind: 'message', role: 'user', content: 'hej', at: '2026-10-08 10:00:00', seq: 1 },
       { kind: 'message', role: 'assistant', content: 'skrevet', at: '2026-10-08 10:00:01', seq: 2 }])
    const s = applyJoin(s0, j)
    expect(s.messages.map((m) => m.content)).toEqual(['hej', 'skrevet', 'mine'])
    expect(s.tokensIn).toBe(107)
  })

  it('a real rebuild keeps the run start time this tab saw (residual R3)', () => {
    const rs = { type: 'run_started', task: 'x', session_id: 's1', seq: 1, seq_first: 1, epoch: E } as any
    const s0: Slice = { ...live({ ...EMPTY_SLICE, loaded: true }, [rs]), runStartedAt: 1000 }
    const s = applyJoin(s0, snap({ seq: 9, persisted_upto: 8, tail: [rs] }))
    expect(s.runStartedAt).toBe(1000)
  })

  it('a rebuild does not borrow the start time of a run this tab never saw start', () => {
    const rs = { type: 'run_started', task: 'x', session_id: 's1', seq: 5, seq_first: 5, epoch: E } as any
    const s0: Slice = { ...EMPTY_SLICE, loaded: true, epoch: E, lastSeq: 2, runStartedAt: 1000 }
    const s = applyJoin(s0, snap({ seq: 9, persisted_upto: 8, tail: [rs] }))
    expect(s.runStartedAt).toBeGreaterThan(1000)
  })

  it('a progress the tab saw part of shows the latest, not the two glued (residual R1)', () => {
    const prog = (seq: number, text: string, seq_first = seq) =>
      ({ type: 'tool_call_progress', id: 't1', tool: 'shell', text, delegation_id: null, session_id: 's1', seq, seq_first, epoch: E }) as any
    const s0: Slice = live({ ...EMPTY_SLICE, loaded: true }, [start(1, 't1'), prog(2, 'step 1/40')])
    const s = applyJoin(s0, snap({ seq: 4, tail: [start(1, 't1'), prog(4, 'step 3/40', 2)] }))
    expect(s.messages.filter((m) => m.role === 'tool').map((m) => m.progress)).toEqual(['step 3/40'])
  })

  it('a replayed run start behind the written line keeps the checklist the timeline gave', () => {
    const steps = [{ text: 'one', status: 'active' }]
    const j = snap({ seq: 9, persisted_upto: 8, tail: [{ type: 'run_started', task: 'x', session_id: 's1', seq: 1, seq_first: 1, epoch: E } as any] },
      [{ kind: 'tool', id: 'c1', tool: 'checklist', args_json: '{}', result_json: JSON.stringify({ steps }), ok: true,
         at: '2026-10-08 10:00:00', seq: 1 } as any])
    const s = applyJoin({ ...EMPTY_SLICE }, j)
    expect(s.plan.map((p) => p.text)).toEqual(['one'])
    expect(s.currentTask).toBe('x')
  })
})

import { useSessionState } from './sessionState'

describe('the join sequence as App runs it', () => {
  it('holds socket events between beginJoin and join, then applies them after the tail', () => {
    const st = useSessionState.getState()
    st.beginJoin('sx')
    st.handleEvents([{ ...tok(5, ' sidst'), session_id: 'sx' } as any])
    expect(useSessionState.getState().get('sx').draft).toBe('')        // held, not applied
    st.join('sx', snap({ seq: 4, tail: [{ ...tok(4, 'Først', 1), session_id: 'sx' } as any] }))
    expect(useSessionState.getState().get('sx').draft).toBe('Først sidst')
  })

  it('cancelJoin releases what it held', () => {
    const st = useSessionState.getState()
    st.beginJoin('sy')
    st.handleEvents([{ ...tok(1, 'hej'), session_id: 'sy' } as any])
    st.cancelJoin('sy')
    expect(useSessionState.getState().get('sy').draft).toBe('hej')
  })
})
