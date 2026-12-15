// @vitest-environment jsdom
/**
 * The socket's feed, as App wires it (createServerEventBatcher): a burst of events applied once per
 * animation frame must leave every store exactly as the same events applied one by one do — and cost
 * the per-session store at most two notifications a frame.
 */
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

// The network edge only: a few side effects re-read something (the overview, a delegation list).
vi.mock('./api', () => ({
  api: new Proxy({} as Record<string, unknown>, {
    get: (_t, name: string) => (name === 'screenshotUrl' ? () => '' : () => Promise.resolve([])),
  }),
}))

import { applyServerEvents, createServerEventBatcher, needsAttention } from './serverEvents'
import type { FrameBatcher } from './frameBatch'
import type { ServerEvent } from './events'
import { useSessionState } from '../store/sessionState'
import { useSessions } from '../store/sessions'
import { useGlobalStats } from '../store/globalStats'
import { useClarify } from '../store/clarify'
import { useWaiting } from '../store/needsYou'
import { flushFrames } from '../test/flushFrames'
import PROMPT_EVENTS from './promptEvents.generated.json'

// ── frames ────────────────────────────────────────────────────────────────────────────────────────
let frames = new Map<number, FrameRequestCallback>()
let nextFrame = 0
function frame() {
  const due = [...frames.values()]
  frames = new Map()
  for (const cb of due) cb(0)
}

// ── a burst ───────────────────────────────────────────────────────────────────────────────────────
const A = 'sess-A'
const B = 'sess-B'

/** 500 events of every kind a run sends, two sessions interleaved, sub-agents inside A's run. */
function burst(): ServerEvent[] {
  const out: Record<string, unknown>[] = []
  const on = (sid: string, e: Record<string, unknown>) => out.push({ ...e, session_id: sid })
  on(A, { type: 'session_status', status: 'running' })
  on(A, { type: 'run_started', task: 'Refactor the parser', model: 'qwen' })
  on(B, { type: 'session_status', status: 'running' })
  on(B, { type: 'run_started', task: 'Write the tests', model: 'qwen' })
  on(A, { type: 'tool_call_start', id: 'cl', tool: 'checklist', args_raw: '{}' })
  on(A, { type: 'tool_call_result', id: 'cl', tool: 'checklist', ok: true, summary: '',
          result: { steps: [{ text: 'read', status: 'active' }, { text: 'fix', status: 'pending' }] } })
  on(A, { type: 'activity_phase', phase: 'execute', title: 'Fix the parser', model: 'qwen', node_id: 'n1' })
  let i = 0
  while (out.length < 480) {
    i++
    const sid = i % 3 === 0 ? B : A
    on(sid, { type: 'assistant_token', delta: `a${i} ` })
    on(sid, { type: 'reasoning_token', delta: `r${i} ` })
    if (i % 7 === 0) {
      on(sid, { type: 'tool_call_start', id: `t${i}`, tool: i % 14 === 0 ? 'files' : 'shell',
                args_raw: JSON.stringify({ action: 'write', path: `src/f${i}.ts`, content: `// ${i}` }) })
      on(sid, { type: 'tool_call_progress', id: `t${i}`, tool: 'shell', text: 'step 1/2' })
      on(sid, { type: 'tool_call_result', id: `t${i}`, tool: 'shell', ok: i % 5 !== 0, summary: `did ${i}`, ms: i,
                result: { url: `http://x/${i}` } })
    }
    if (i % 11 === 0) {
      const d = `d${i}`
      on(A, { type: 'delegation_started', id: d, employee: 'worker', role: 'dev', task: `Task ${i}`,
              parent_delegation_id: null, node_id: 'n1' })
      on(A, { type: 'assistant_token', delta: `sub${i} `, delegation_id: d })
      on(A, { type: 'reasoning_token', delta: `subr${i} `, delegation_id: d })
      on(A, { type: 'tool_call_start', id: `s${i}`, tool: 'shell', args_raw: '{}', delegation_id: d })
      on(A, { type: 'behaviour_spoke', name: 'careful', tokens: 12, delegation_id: d })
      on(A, { type: 'token_usage', prompt: 100, completion: 20, delegation_id: d })
      if (i % 22 === 0) on(A, { type: 'run_finished', delegation_id: d })
      on(A, { type: 'delegation_complete', id: d, ok: i % 4 !== 0, result: `report ${i}` })
    }
    if (i % 13 === 0) on(sid, { type: 'notice', message: `notice ${i}` })
    if (i % 17 === 0) on(sid, { type: 'context_usage', used: i * 100, limit: 32000, label: 'main', bill: [] })
    if (i % 19 === 0) on(sid, { type: 'token_usage', prompt: i, completion: i / 2 })
    if (i % 23 === 0) on(sid, { type: 'assistant_message_complete', content: `reply ${i}` })
    if (i % 29 === 0) on(sid, { type: 'lead_note', comment: `lead ${i}`, outcome: 'done', task: 'n1' })
    if (i % 31 === 0) on(sid, { type: 'loop_progress', count: 1, limit: 3 })
  }
  on(A, { type: 'knowledge_used', skills: ['parsing'], memory: 2 })
  on(B, { type: 'context_compressed' })
  on(A, { type: 'assistant_message_complete', content: 'All done' })
  on(A, { type: 'run_finished' })
  on(B, { type: 'run_finished' })
  on(A, { type: 'session_status', status: 'done' })
  on(B, { type: 'session_status', status: 'idle' })
  while (out.length < 500) on(A, { type: 'token_usage', prompt: 1, completion: 1 })
  return out.slice(0, 500) as unknown as ServerEvent[]
}

/** The stores' state, with the ids the store mints (m…, cockpit log ids) replaced by the order they
 *  first appear in — two runs of the same events mint different numbers for the same rows. */
function snapshot(): string {
  const raw = JSON.stringify({
    slices: useSessionState.getState().slices,
    sessions: useSessions.getState().sessions,
    global: { in: useGlobalStats.getState().tokensIn, out: useGlobalStats.getState().tokensOut },
  })
  const seen = new Map<string, number>()
  const canon = (k: string) => { if (!seen.has(k)) seen.set(k, seen.size); return seen.get(k) }
  return raw
    .replace(/"id":"m\d+"/g, (x) => `"id":"#${canon(x)}"`)
    .replace(/"logId":\d+/g, (x) => `"logId":${canon(x)}`)
}

function reset() {
  useSessionState.setState({ slices: {} })
  useSessions.setState({
    sessions: [
      { id: A, project_id: 'p1', title: 'Session A', status: 'idle', pinned: 0 },
      { id: B, project_id: 'p1', title: 'Session B', status: 'idle', pinned: 0 },
    ] as never,
    // Neither is on screen: what a selected session also re-reads is the network, not the subject.
    selectedId: 'sess-other',
  })
  useGlobalStats.setState({ tokensIn: 0, tokensOut: 0 })
  useClarify.setState({ pending: [] })
}

let notifications = 0
let unsubscribe = () => {}
let batcher: FrameBatcher<ServerEvent> | null = null

beforeEach(() => {
  vi.useFakeTimers({ toFake: ['setTimeout', 'clearTimeout', 'setInterval', 'clearInterval', 'Date'] })
  vi.setSystemTime(new Date('2026-09-24T12:00:00Z'))
  frames = new Map()
  nextFrame = 0
  vi.stubGlobal('requestAnimationFrame', (cb: FrameRequestCallback) => { frames.set(++nextFrame, cb); return nextFrame })
  vi.stubGlobal('cancelAnimationFrame', (id: number) => { frames.delete(id) })
  Object.defineProperty(document, 'hidden', { configurable: true, get: () => false })
  vi.spyOn(console, 'error').mockImplementation(() => {})
  reset()
  notifications = 0
  unsubscribe = useSessionState.subscribe(() => { notifications++ })
})

afterEach(() => {
  unsubscribe()
  batcher?.dispose()
  batcher = null
  vi.useRealTimers()
  vi.unstubAllGlobals()
  vi.restoreAllMocks()
})

describe('a burst of 500 mixed events', () => {
  it('leaves every store as applying them one by one does', () => {
    const events = burst()
    expect(events).toHaveLength(500)
    expect(new Set(events.map((e) => e.type)).size).toBeGreaterThanOrEqual(18)

    // One by one: what the socket did before batching, one store update per message.
    for (const e of events) applyServerEvents([e])
    const oneByOne = snapshot()
    expect(notifications).toBe(500)

    reset()
    notifications = 0
    batcher = createServerEventBatcher()
    for (const e of events) batcher.push(e)
    expect(notifications).toBe(0)  // nothing until the frame
    frame()
    expect(notifications).toBe(1)
    expect(snapshot()).toBe(oneByOne)
    // …and it is a real run's end state, not two empty ones compared.
    const a = useSessionState.getState().get(A)
    expect(a.running).toBe(false)
    expect(a.messages.filter((m) => m.role === 'subagent').length).toBeGreaterThan(5)
    expect(a.messages.at(-1)?.content).toBe('All done')
    expect(useSessions.getState().sessions.find((s) => s.id === A)?.status).toBe('done')
  })

  it('costs the per-session store at most two notifications a frame, spread over frames', () => {
    const events = burst()
    for (const e of events) applyServerEvents([e])
    const oneByOne = snapshot()

    reset()
    notifications = 0
    batcher = createServerEventBatcher()
    const perFrame: number[] = []
    for (let k = 0; k < events.length; k++) {
      batcher.push(events[k])
      if ((k + 1) % 37 === 0) {
        const before = notifications
        frame()
        perFrame.push(notifications - before)
      }
    }
    const before = notifications
    frame()
    perFrame.push(notifications - before)
    expect(perFrame.length).toBe(Math.floor(500 / 37) + 1)
    expect(Math.max(...perFrame)).toBeLessThanOrEqual(2)
    expect(snapshot()).toBe(oneByOne)
  })

  it('is driven by flushFrames the same way', () => {
    const events = burst()
    for (const e of events) applyServerEvents([e])
    const oneByOne = snapshot()
    reset()
    batcher = createServerEventBatcher()
    for (const e of events) batcher.push(e)
    flushFrames()
    expect(snapshot()).toBe(oneByOne)
  })
})

describe('who needs you, per session (C4 Task 5, final fix I4)', () => {
  it('session_needs_you is kept for every session, also one of a project that is not open', () => {
    useSessions.setState({ sessions: [{ id: A, title: 'a', status: 'running', pinned: 0 }] as any,
                           selectedId: A })
    applyServerEvents([{ type: 'session_needs_you', session_id: B, project_id: 'pOther', count: 2 } as ServerEvent])
    expect(useWaiting.getState().bySession[B]).toEqual({ project_id: 'pOther', count: 2 })
    applyServerEvents([{ type: 'session_needs_you', session_id: B, project_id: 'pOther', count: 0 } as ServerEvent])
    expect(useWaiting.getState().bySession[B]).toBeUndefined()
  })

  it('is applied at once: it is how a session elsewhere says it waits for you', () => {
    expect(needsAttention({ type: 'session_needs_you' })).toBe(true)
  })
})

describe('what needs the person does not wait for a frame', () => {
  it.each([
    ['clarify_requested'], ['approval_requested'], ['password_requested'], ['blocked_task'],
    ['verify_escalation'], ['run_error'],
  ])('%s is applied at once', (type) => {
    expect(needsAttention({ type })).toBe(true)
  })

  // The engine's own prompt set, as the backend test writes it (tests/backend/
  // test_prompt_events_shared_with_frontend.py): a prompt type added there is urgent here, with no
  // second list to forget.
  it('every prompt the engine keeps pending is applied at once', () => {
    expect(PROMPT_EVENTS.length).toBeGreaterThanOrEqual(5)
    for (const type of PROMPT_EVENTS) expect(needsAttention({ type })).toBe(true)
  })

  it('nothing streamed is', () => {
    for (const type of ['assistant_token', 'reasoning_token', 'tool_call_start', 'tool_call_result', 'notice',
      'run_finished', 'session_status', 'delegation_started', 'context_usage']) {
      expect(needsAttention({ type })).toBe(false)
    }
  })

  it('a question lands at once, after the tokens queued before it, and the rest waits for the frame', () => {
    useSessions.setState({ selectedId: A })
    batcher = createServerEventBatcher()
    batcher.push({ type: 'assistant_token', delta: 'Let me ask ', session_id: A } as ServerEvent)
    batcher.push({ type: 'tool_call_start', id: 'q', tool: 'clarify', args_raw: '{}', session_id: A } as ServerEvent)
    batcher.push({ type: 'clarify_requested', id: 'c1', question: 'Which file?', session_id: A } as ServerEvent)
    // No frame has passed: the question is on screen, and the store already holds what came before it.
    expect(useClarify.getState().pending.map((c) => c.id)).toEqual(['c1'])
    const a = useSessionState.getState().get(A)
    expect(a.messages.map((m) => m.role)).toEqual(['thought', 'tool'])
    expect(notifications).toBe(1)
    batcher.push({ type: 'assistant_token', delta: 'later', session_id: A } as ServerEvent)
    expect(useSessionState.getState().get(A).draft).toBe('')
    frame()
    expect(useSessionState.getState().get(A).draft).toBe('later')
  })

  it('a run that failed lands at once', () => {
    batcher = createServerEventBatcher()
    batcher.push({ type: 'run_started', task: 'x', session_id: A } as ServerEvent)
    batcher.push({ type: 'run_error', message: 'model went away', session_id: A } as ServerEvent)
    const a = useSessionState.getState().get(A)
    expect(a.running).toBe(false)
    expect(a.messages.at(-1)).toMatchObject({ role: 'error', content: 'model went away' })
  })

  it('one event that throws costs only itself', () => {
    batcher = createServerEventBatcher()
    // Malformed: the reducer reads `skills.length` and throws. The socket used to drop just that
    // message; a frame must not lose the events around it.
    const bad = { type: 'knowledge_used', session_id: A } as unknown as ServerEvent
    batcher.push({ type: 'assistant_token', delta: 'before ', session_id: A } as ServerEvent)
    batcher.push(bad)
    batcher.push({ type: 'assistant_token', delta: 'after', session_id: A } as ServerEvent)
    frame()
    expect(useSessionState.getState().get(A).draft).toBe('before after')
  })
})

// A3 final review I2: the person's own writes go straight to the store; socket events wait for the
// frame. Every local write first hands on what is queued, so it can never land above an event the
// server sent before it. One choke point (sessionState's `update`) covers all of them.
describe('a local write never overtakes a queued event', () => {
  it.each([
    ['addUserMessage', () => useSessionState.getState().addUserMessage(A, 'steer'), 'user'],
    ['addNote', () => useSessionState.getState().addNote(A, 'Queued as the next task.'), 'note'],
  ] as const)('%s after a queued tool call lands below it', (_name, write, role) => {
    batcher = createServerEventBatcher()
    batcher.push({ type: 'tool_call_start', id: 't1', tool: 'shell', args_raw: '{}', session_id: A } as ServerEvent)
    write()
    frame()
    expect(useSessionState.getState().get(A).messages.map((m) => m.role)).toEqual(['tool', role])
  })

  it('a truncation after a queued reply truncates it too, as it would have in arrival order', () => {
    useSessionState.getState().addUserMessage(A, 'question')
    const q = useSessionState.getState().get(A).messages[0].id
    batcher = createServerEventBatcher()
    batcher.push({ type: 'assistant_message_complete', content: 'answer', session_id: A } as ServerEvent)
    useSessionState.getState().truncateFrom(A, q)
    frame()
    expect(useSessionState.getState().get(A).messages).toEqual([])
  })
})

describe('the computer-use card', () => {
  const card = { type: 'app_access_requested', id: 'c9', app: 'Calculator', bundle_id: 'com.apple.calculator',
                 question: 'Glyph wants to see and operate Calculator — allow for this session?' }

  it('is a prompt: applied at once', () => {
    expect(needsAttention({ type: 'app_access_requested' })).toBe(true)
    expect(needsAttention({ type: 'computer_status' })).toBe(false)
  })

  it("lands on the selected session's approvals, and not on another's", async () => {
    const { useApprovals } = await import('../store/approvals')
    useApprovals.setState({ pending: [] })
    useSessions.setState({ selectedId: A })
    applyServerEvents([{ ...card, session_id: B } as any])
    expect(useApprovals.getState().pending).toEqual([])
    applyServerEvents([{ ...card, session_id: A } as any])
    expect(useApprovals.getState().pending).toEqual([{ id: 'c9', command: '', app: 'Calculator',
                                                        question: card.question }])
    applyServerEvents([{ ...card, session_id: A } as any])          // the same card twice is one card
    expect(useApprovals.getState().pending).toHaveLength(1)
  })
})

// ── the model-call push carries each server's writing speed ──────────────────────────────────────
describe('an llm_queue event', () => {
  it('hands the speed to the store beside the calls', async () => {
    const { useLlmQueue } = await import('../store/llmQueue')
    useLlmQueue.setState({ calls: [], speed: {} })
    const speed = { primary: { tok_s: 41.5, ttft_ms: 2100, model: 'm', samples: 4, at: 1 } }
    applyServerEvents([{ type: 'llm_queue', calls: [], speed } as ServerEvent])
    expect(useLlmQueue.getState().speed).toEqual(speed)
  })
})
