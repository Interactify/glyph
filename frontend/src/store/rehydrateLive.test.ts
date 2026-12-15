/**
 * Reopening a session that is running right now (reload, then open it).
 *
 * App asks for the timeline when a session opens; for a running session the socket's events reach the
 * slice before that answer does. The slice is then non-empty, and a rehydrate that refused to touch a
 * populated slice marked it loaded and dropped the history: the screen showed the live run's last five
 * rows while the server held twenty. History and live rows must both be there, once each, history first.
 */
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { useSessionState, type Message } from './sessionState'
import { createFrameBatcher, type FrameBatcher } from '../lib/frameBatch'
import type { TimelineItem } from '../lib/api'

const S = 'sess-running'
const slice = () => useSessionState.getState().get(S)
const rehydrate = (items: TimelineItem[]) => useSessionState.getState().rehydrate(S, items)
const ev = (e: Record<string, unknown>) => ({ ...e, session_id: S }) as never

/** A row as a person reads it: who, and what. */
const line = (m: Message) =>
  m.role === 'tool' ? `tool:${m.refId}:${m.status}`
    : m.role === 'subagent' ? `subagent:${m.refId}:${m.status}:${m.content}`
      : `${m.role}:${m.content}`

// What the server has for this session: earlier runs, persisted.
const TIMELINE: TimelineItem[] = [
  { kind: 'message', id: 'db1', seq: 1, role: 'user', content: 'Build the parser', at: '2026-09-25 10:00:00' },
  { kind: 'message', id: 'db2', seq: 2, role: 'thought', content: 'Reading the grammar first', at: '2026-09-25 10:00:01' },
  { kind: 'tool', id: 'h1', seq: 3, tool: 'shell', args_json: '{"command":"ls"}', result_json: '{}', ok: 1, summary: 'exit 0', ms: 10, at: '2026-09-25 10:00:02' },
  { kind: 'delegation', id: 'hd1', seq: 4, task: 'Write the lexer', title: 'Write the lexer', status: 'done', result: 'lexer.ts', ms: 900, at: '2026-09-25 10:00:03' },
  { kind: 'message', id: 'db3', seq: 5, role: 'assistant', content: 'Parser built.', at: '2026-09-25 10:05:00' },
  { kind: 'message', id: 'db4', seq: 6, role: 'user', content: 'Now add tests', at: '2026-09-25 10:06:00' },
]
const HISTORY_LINES = [
  'user:Build the parser', 'thought:Reading the grammar first', 'tool:h1:done',
  'subagent:hd1:done:Write the lexer', 'assistant:Parser built.', 'user:Now add tests',
]

// Animation frames, held by hand: nothing the batcher queues is applied until a frame is let run.
let frames: FrameRequestCallback[] = []
const runFrame = () => { const due = frames; frames = []; for (const cb of due) cb(0) }
let batcher: FrameBatcher<never>

beforeEach(() => {
  useSessionState.setState({ slices: {} })
  frames = []
  vi.stubGlobal('requestAnimationFrame', (cb: FrameRequestCallback) => { frames.push(cb); return frames.length })
  vi.stubGlobal('cancelAnimationFrame', () => {})
  // The socket's feed, as App wires it: queued per frame, then one store update.
  batcher = createFrameBatcher<never>((events) => useSessionState.getState().handleEvents(events))
  // The clock, and only the clock: the live rows are stamped a minute after the history's last row.
  vi.useFakeTimers({ toFake: ['Date'] })
  vi.setSystemTime(new Date('2026-09-25T10:08:01Z'))
})
afterEach(() => {
  batcher.dispose()
  vi.useRealTimers()
  vi.unstubAllGlobals()
})

describe('reopening a running session', () => {
  it('shows the history AND the live run when the socket beats the timeline', () => {
    // The live run, as the socket delivers it after the reload — one frame applied...
    batcher.push(ev({ type: 'tool_call_start', id: 'live1', tool: 'shell', args_raw: '{}' }))
    batcher.push(ev({ type: 'tool_call_result', id: 'live1', tool: 'shell', ok: true, summary: 'ok', result: {}, ms: 5 }))
    batcher.push(ev({ type: 'assistant_token', delta: 'Checking the test runner' }))
    batcher.push(ev({ type: 'tool_call_start', id: 'live2', tool: 'files', args_raw: '{}' }))
    runFrame()
    // ...and one still waiting for its frame when the timeline answers.
    batcher.push(ev({ type: 'tool_call_start', id: 'live3', tool: 'shell', args_raw: '{}' }))
    expect(slice().messages.map(line)).toEqual(['tool:live1:done', 'thought:Checking the test runner', 'tool:live2:running'])

    rehydrate(TIMELINE)

    expect(slice().loaded).toBe(true)
    expect(slice().messages.map(line)).toEqual([
      ...HISTORY_LINES,
      'tool:live1:done', 'thought:Checking the test runner', 'tool:live2:running', 'tool:live3:running',
    ])
    // Row keys stay unique across the merge.
    expect(new Set(slice().messages.map((m) => m.id)).size).toBe(slice().messages.length)
    // The history's steps reach the activity rail too, ahead of the live ones.
    expect(slice().activity.map((r) => r.id)).toEqual(['h1', 'live1', 'live2', 'live3'])

    // The run carries on: its rows keep landing after everything, and a live row still updates.
    batcher.push(ev({ type: 'tool_call_result', id: 'live2', tool: 'files', ok: true, summary: 'wrote', result: {}, ms: 3 }))
    batcher.push(ev({ type: 'assistant_message_complete', content: 'Tests added.' }))
    runFrame()
    expect(slice().messages.map(line).slice(-4)).toEqual(
      ['thought:Checking the test runner', 'tool:live2:done', 'tool:live3:running', 'assistant:Tests added.'])
  })

  it('keeps the live run\'s cockpit when it merges (it is the run on screen)', () => {
    batcher.push(ev({ type: 'activity_phase', phase: 'execute', title: 'Add tests', model: 'qwen', node_id: 'n1' }))
    batcher.push(ev({ type: 'tool_call_start', id: 'live1', tool: 'shell', args_raw: '{}' }))
    runFrame()
    rehydrate(TIMELINE)
    expect(slice().currentActivity?.title).toBe('Add tests')
    expect(slice().cockpitLog.length).toBeGreaterThan(0)
  })

  it('a live row the timeline also carries appears once', () => {
    const timeline: TimelineItem[] = [
      ...TIMELINE,
      { kind: 'tool', id: 'both1', seq: 7, tool: 'shell', args_json: '{}', result_json: '{}', ok: 1, summary: 'persisted', ms: 7, at: '2026-09-25 10:07:00' },
      // Created before it ran, so the server has it while it is still running.
      { kind: 'delegation', id: 'dA', seq: 8, task: 'Write tests for the lexer', title: 'Lexer tests', status: 'running', node_id: 'n4', at: '2026-09-25 10:07:01' },
      { kind: 'delegation', id: 'dB', seq: 9, task: 'Write tests for the parser', title: 'Parser tests', status: 'running', at: '2026-09-25 10:07:02' },
      { kind: 'message', id: 'db9', seq: 10, role: 'assistant', content: 'Both suites written.', at: '2026-09-25 10:08:00' },
    ]
    batcher.push(ev({ type: 'tool_call_start', id: 'both1', tool: 'shell', args_raw: '{}' }))
    batcher.push(ev({ type: 'tool_call_result', id: 'both1', tool: 'shell', ok: true, summary: 'live', result: {}, ms: 7 }))
    batcher.push(ev({ type: 'delegation_started', id: 'dA', employee: 'member', role: 'dev', task: 'Lexer tests', parent_delegation_id: null }))
    // dB started before the reload: this tab only sees it end, and gives it a line of its own.
    batcher.push(ev({ type: 'delegation_complete', id: 'dB', ok: true, result: 'parser.test.ts', status: 'done' }))
    batcher.push(ev({ type: 'assistant_message_complete', content: 'Both suites written.' }))
    batcher.push(ev({ type: 'tool_call_start', id: 'only-live', tool: 'shell', args_raw: '{}' }))
    runFrame()

    rehydrate(timeline)

    expect(slice().messages.map(line)).toEqual([
      ...HISTORY_LINES,
      'tool:both1:done',
      'subagent:dA:running:Lexer tests',
      // The server's label, the live outcome.
      'subagent:dB:done:Parser tests',
      'assistant:Both suites written.',
      'tool:only-live:running',
    ])
    const dB = slice().messages.find((m) => m.refId === 'dB')!
    expect(dB.summary).toBe('parser.test.ts')
    const dA = slice().messages.find((m) => m.refId === 'dA')!
    expect(dA.nodeId).toBe('n4')
    expect(slice().activity.filter((r) => r.id === 'both1')).toHaveLength(1)

    // The merged rows are still the ones live events address.
    batcher.push(ev({ type: 'delegation_complete', id: 'dA', ok: false, result: 'failed', status: 'error' }))
    runFrame()
    expect(slice().messages.filter((m) => m.refId === 'dA').map(line)).toEqual(['subagent:dA:error:Lexer tests'])
  })

  it('does not drop a repeated line the person really said twice', () => {
    // "continue" in the history, and "continue" sent again in this visit: two rows.
    useSessionState.getState().addUserMessage(S, 'continue')
    rehydrate([{ kind: 'message', id: 'x1', seq: 1, role: 'user', content: 'continue', at: '2026-09-25 09:00:00' },
               { kind: 'message', id: 'x2', seq: 2, role: 'assistant', content: 'Done.', at: '2026-09-25 09:01:00' }])
    expect(slice().messages.map(line)).toEqual(['user:continue', 'assistant:Done.', 'user:continue'])
  })

  it('a session with no live rows rehydrates exactly as before', () => {
    // Opening it marks it running before the timeline lands — state, not rows.
    useSessionState.getState().markRunningIf(S, true)
    batcher.push(ev({ type: 'activity_phase', phase: 'execute', title: 'X', model: 'm', node_id: 'n' }))
    runFrame()
    rehydrate(TIMELINE)
    expect(slice().messages.map(line)).toEqual(HISTORY_LINES)
    expect(slice().activity.map((r) => r.id)).toEqual(['h1'])
    expect(slice().cockpitLog).toEqual([])
    expect(slice().currentActivity).toBeNull()
    expect(slice().loaded).toBe(true)
  })

  it('a loaded session is not rehydrated twice', () => {
    rehydrate(TIMELINE)
    batcher.push(ev({ type: 'tool_call_start', id: 'live1', tool: 'shell', args_raw: '{}' }))
    runFrame()
    rehydrate(TIMELINE)  // switching back to it asks for the timeline again
    expect(slice().messages.map(line)).toEqual([...HISTORY_LINES, 'tool:live1:running'])
  })
})
