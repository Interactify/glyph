// @vitest-environment jsdom
/**
 * Render counts — spec §3's "streaming renders at most once per animation frame" and "a token in
 * session A does not re-render session B's UI", measured on the whole app rather than asserted in a
 * comment.
 *
 * The harness mounts <App /> with two sessions (A open, B beside it) and REAL store instances, and
 * feeds it through the app's own WebSocket handler: `connect` is replaced only at the socket, so each
 * event goes through App's dispatcher exactly as a frame off the wire does (JSON in, one event per
 * task — each in its own act(), because a real socket delivers one message per macrotask and React
 * batches only within one). Animation frames are a manual queue: nothing runs "per frame" until the
 * test says a frame has passed. Timers and the clock are frozen, so no run clock or poll can add a
 * render the test did not cause.
 *
 * What is counted:
 *   - commits of a subtree, with React's <Profiler onRender> (the conversation, the status bar, the
 *     sidebar, and session B's sidebar row);
 *   - renders of the conversation pane's own body (the list's owner), counted inside it;
 *   - renders of the conversation's ROWS, by their content: every assistant row renders its text
 *     through <Markdown>, and the seeded rows' text starts with ROW;
 *   - renders of EVERY row, whatever its kind — user, assistant, tool, sub-agent, lead — by message
 *     id, through the row's own probe (lib/renderProbe, a no-op the app calls and this file counts).
 *     The Markdown count sees assistant rows only; a tool or sub-agent row handed an inline prop
 *     re-rendered per frame and nothing here noticed (A3 final review M1).
 * The components are wrapped, never replaced: each wrapper renders the real component, keeps its
 * memo/forwardRef shape, and only counts.
 *
 * Numbers measured before A3 (2026-09-24) are in the ledger's task-1 report, and after in task-4's.
 * The four Task 1 left skipped for Task 4 now run — a number here is never loosened to pass.
 */
import { Profiler } from 'react'
import { act, cleanup, fireEvent, render, screen } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

type Tally = { commits: Record<string, number>; bodies: Record<string, number>; rows: number; byRow: Record<string, number> }
const tally = vi.hoisted<Tally>(() => ({ commits: {}, bodies: {}, rows: 0, byRow: {} }))
const ROW = vi.hoisted(() => 'seeded row ')

// The socket's two callbacks, as App registers them.
const socket = vi.hoisted(() => ({
  onEvent: null as null | ((e: unknown) => void),
  onStatus: null as null | ((up: boolean) => void),
}))
vi.mock('../lib/ws', () => ({
  connect: (onEvent: (e: unknown) => void, onStatus?: (up: boolean) => void) => {
    socket.onEvent = onEvent
    socket.onStatus = onStatus ?? null
    return { close: () => {}, send: () => {} }
  },
}))

// Every network call answers an empty list — the panels' mount-time reads are not the subject.
vi.mock('../lib/api', () => ({
  NO_PROJECT_ID: 'no-project',
  api: new Proxy({} as Record<string, unknown>, {
    get: (_t, name: string) => (name === 'screenshotUrl'
      ? () => ''
      : () => Promise.resolve([])),
  }),
}))

/**
 * The same component, counted: its body renders into `tally.bodies[id]`, and every commit of its
 * subtree into `tally.commits[id]` (a Profiler INSIDE the memo boundary, so a parent render the memo
 * absorbs is not counted as one of its commits). Plain, memo and forwardRef components keep their
 * shape, so a later task that memoises one does not silently change what is measured.
 */
const instrument = vi.hoisted(() => (id: string, C: any, wrap: {
  Profiler: any; createElement: any; memo: any; forwardRef: any
}) => {
  const MEMO = Symbol.for('react.memo')
  const FORWARD = Symbol.for('react.forward_ref')
  const isMemo = C && typeof C === 'object' && C.$$typeof === MEMO
  const inner = isMemo ? C.type : C
  const isForward = inner && typeof inner === 'object' && inner.$$typeof === FORWARD
  const onRender = () => { tally.commits[id] = (tally.commits[id] ?? 0) + 1 }
  const body = (render: () => unknown) => {
    tally.bodies[id] = (tally.bodies[id] ?? 0) + 1
    return wrap.createElement(wrap.Profiler, { id, onRender }, render())
  }
  let counted: any
  if (isForward) counted = wrap.forwardRef((p: any, ref: any) => body(() => inner.render(p, ref)))
  else if (typeof inner === 'function') counted = (p: any) => body(() => inner(p))
  else throw new Error(`instrument(${id}): not a function, memo or forwardRef component`)
  return isMemo ? wrap.memo(counted, C.compare) : counted
})

vi.mock('../components/ConversationPane', async (orig) => {
  const m = await orig<typeof import('../components/ConversationPane')>()
  const React = await import('react')
  return { ...m, ConversationPane: instrument('conversation', m.ConversationPane, React) }
})
vi.mock('../components/StatusBar', async (orig) => {
  const m = await orig<typeof import('../components/StatusBar')>()
  const React = await import('react')
  return { ...m, StatusBar: instrument('statusBar', m.StatusBar, React) }
})
vi.mock('../components/ProjectSidebar', async (orig) => {
  const m = await orig<typeof import('../components/ProjectSidebar')>()
  const React = await import('react')
  return { ...m, ProjectSidebar: instrument('sidebar', m.ProjectSidebar, React) }
})
// A conversation row's text: counted when it is one of the seeded rows, then rendered for real.
vi.mock('../components/Markdown', async (orig) => {
  const m = await orig<typeof import('../components/Markdown')>()
  const React = await import('react')
  const Counted = (p: { children: string }) => {
    if (typeof p.children === 'string' && p.children.startsWith(ROW)) tally.rows++
    return React.createElement(m.Markdown, p)
  }
  return { ...m, Markdown: Counted }
})

// Every conversation row, by message id.
vi.mock('../lib/renderProbe', () => ({
  renderProbe: (what: string, id: string) => {
    if (what === 'row') tally.byRow[id] = (tally.byRow[id] ?? 0) + 1
  },
}))

// jsdom has no 2D canvas; the pixel field draws nothing without one.
HTMLCanvasElement.prototype.getContext = (() => null) as unknown as HTMLCanvasElement['getContext']

import App from '../App'
import { SessionRow } from '../components/ProjectSidebar'
import { useProjects } from '../store/projects'
import { useSessions } from '../store/sessions'
import { useSettings } from '../store/settings'
import { useQueue } from '../store/queue'
import { useLlmQueue } from '../store/llmQueue'
import { useInbox } from '../store/inbox'
import { useProcesses } from '../store/processes'
import { useOverview } from '../store/overview'
import { useGlobalStats } from '../store/globalStats'
import { useModelStatus } from '../store/modelStatus'
import { useKnowledge } from '../store/knowledge'
import { useAuth } from '../store/auth'
import { useSessionState } from '../store/sessionState'
import { useComposer, COMPOSER_DEFAULTS } from '../store/composer'
import { useRail } from '../store/rail'
import { useOpenChats } from '../store/openChats'
import type { OpenChat, TimelineItem } from '../lib/api'

// ── frames ────────────────────────────────────────────────────────────────────────────────────────
// A manual animation-frame queue: a callback asked for now runs when the test says a frame passed.
let frames = new Map<number, FrameRequestCallback>()
let frameId = 0
let framesRun = 0
function installFrames() {
  frames = new Map()
  frameId = 0
  framesRun = 0
  vi.stubGlobal('requestAnimationFrame', (cb: FrameRequestCallback) => { frames.set(++frameId, cb); return frameId })
  vi.stubGlobal('cancelAnimationFrame', (id: number) => { frames.delete(id) })
}
/** One animation frame: everything queued before it runs; what those callbacks queue waits for the next. */
function frame() {
  const due = [...frames.values()]
  frames = new Map()
  framesRun++
  act(() => { for (const cb of due) cb(performance.now()) })
}

// ── the wire ──────────────────────────────────────────────────────────────────────────────────────
/** One WebSocket message: serialised and parsed like a frame off the wire, in its own task. */
function deliver(e: Record<string, unknown>) {
  const handler = socket.onEvent
  if (!handler) throw new Error('App never connected its socket')
  act(() => handler(JSON.parse(JSON.stringify(e))))
}

// ── the app ───────────────────────────────────────────────────────────────────────────────────────
const A = 'sess-A'
const B = 'sess-B'
const ROWS = 40

/** Replace a store's own loaders with no-ops (the panels fetch on mount; not the subject here). */
function quiet(store: { setState: (patch: Record<string, unknown>) => void }, ...names: string[]) {
  const patch: Record<string, unknown> = {}
  for (const n of names) patch[n] = vi.fn(async () => ({}))
  store.setState(patch)
}

/** ROWS messages, then one of every other kind a conversation shows: tool calls, finished
 *  sub-agents, a lead note — the rows the Markdown count cannot see. Each tool call sits on its own
 *  between two messages: two in a row are a burst (lib/workFold), one line until it is opened. */
const tool = (sid: string, i: number): TimelineItem => ({
  kind: 'tool', id: `${sid}-tool-${i}`, tool: 'shell', args_json: JSON.stringify({ command: `ls ${i}` }),
  result_json: '{}', ok: 1, summary: `listed ${i}`, ms: 12, at: '2026-09-24 10:00:01',
})
const history = (sid: string): TimelineItem[] => [
  ...Array.from({ length: ROWS }, (_, i): TimelineItem[] => [{
    kind: 'message', role: i % 2 ? 'assistant' : 'user', content: `${ROW}${sid} ${i}`, at: '2026-09-24 10:00:00',
  }, ...(i % 2 === 0 && i < 12 ? [tool(sid, i / 2)] : [])]).flat(),
  ...Array.from({ length: 3 }, (_, i): TimelineItem => ({
    kind: 'delegation', id: `${sid}-sub-${i}`, task: `Sub-task ${i}`, title: `Sub-task ${i}`, status: 'done',
    result: `report ${i}`, ms: 4000, at: '2026-09-24 10:00:02',
  })),
  { kind: 'message', role: 'lead', content: 'The parser work is on track.', at: '2026-09-24 10:00:03' },
]
const SEEDED = ROWS + 6 + 3 + 1

function zero() {
  tally.commits = {}
  tally.bodies = {}
  tally.rows = 0
  tally.byRow = {}
  framesRun = 0
}
/** Row renders of every kind, summed — and by role, to say which kind it was when one is not 0. */
const rowRenders = () => Object.values(tally.byRow).reduce((a, b) => a + b, 0)
const rowRendersByRole = (sid: string) => {
  const out: Record<string, number> = {}
  for (const m of useSessionState.getState().get(sid).messages) {
    const n = tally.byRow[m.id] ?? 0
    if (n) out[m.role] = (out[m.role] ?? 0) + n
  }
  return out
}
const commits = (id: string) => tally.commits[id] ?? 0
const bodies = (id: string) => tally.bodies[id] ?? 0

let rowBCommits = 0
const chat = (id: string, title: string) =>
  ({ id, project_id: 'p1', project_name: 'Glyph', project_hidden: 0, title, status: 'idle', pinned: 0 }) as OpenChat
function RowFromStore({ id }: { id: string }) {
  const c = useOpenChats((s) => s.chats.find((x) => x.id === id))
  return c ? <SessionRow chat={c} active={false} onOpen={() => {}} onOpenProject={() => {}} /> : null
}

/** The app with A open and running, B beside it, both with history — then every count at zero. */
async function mountApp() {
  quiet(useAuth, 'checkStatus')
  quiet(useProjects, 'load')
  quiet(useSettings, 'load')
  quiet(useGlobalStats, 'load')
  quiet(useQueue, 'load')
  quiet(useLlmQueue, 'load')
  quiet(useInbox, 'load')
  quiet(useProcesses, 'load')
  quiet(useOverview, 'load')
  quiet(useModelStatus, 'refresh')
  quiet(useKnowledge, 'load')
  quiet(useSessions, 'load')
  useProjects.setState({ projects: [{ id: 'p1', name: 'Glyph', role: '' }] as never, selectedId: 'p1' })
  useSessions.setState({
    sessions: [
      { id: A, project_id: 'p1', title: 'Session A', status: 'idle', pinned: 0 },
      { id: B, project_id: 'p1', title: 'Session B', status: 'idle', pinned: 0 },
    ],
    selectedId: A,
  })
  useSessionState.setState({ slices: {} })
  useSessionState.getState().rehydrate(A, history(A))
  useSessionState.getState().rehydrate(B, history(B))
  useComposer.setState({ ...COMPOSER_DEFAULTS })
  useRail.setState({ open: false })

  render(<App />)
  // B's row on its own, beside the app, under its own Profiler: the row the spec names. It is fed
  // the way the sidebar feeds it, its own chat out of the open-chats store.
  render(<Profiler id="rowB" onRender={() => { rowBCommits++ }}><RowFromStore id={B} /></Profiler>)
  await act(async () => { await vi.advanceTimersByTimeAsync(0) })
  // The sidebar's mount-time read has answered (empty); the open chats are A and B, as the server
  // would list them.
  act(() => useOpenChats.setState({ chats: [chat(A, 'Session A'), chat(B, 'Session B')], loaded: true }))
  act(() => socket.onStatus?.(true))

  // A starts working, as the server says it.
  deliver({ type: 'session_status', session_id: A, status: 'running' })
  deliver({ type: 'run_started', session_id: A, task: 'Refactor the parser', model: 'qwen' })
  frame()
  frame()
  await act(async () => { await vi.advanceTimersByTimeAsync(0) })
  expect(screen.getByText(`${ROW}${A} 1`)).toBeInTheDocument()  // the rows really are on screen
  zero()
  rowBCommits = 0
}

beforeEach(() => {
  vi.useFakeTimers({ toFake: ['setTimeout', 'clearTimeout', 'setInterval', 'clearInterval', 'Date'] })
  vi.setSystemTime(new Date('2026-09-24T12:00:00Z'))
  installFrames()
  // A visible tab: work "per frame" is only deferred while someone can see the frames.
  Object.defineProperty(document, 'visibilityState', { configurable: true, get: () => 'visible' })
  Object.defineProperty(document, 'hidden', { configurable: true, get: () => false })
  ;(Element.prototype as unknown as { scrollIntoView: unknown }).scrollIntoView = vi.fn()
})

afterEach(() => {
  cleanup()
  vi.useRealTimers()
  vi.unstubAllGlobals()
})

// ── 200 tokens for A ──────────────────────────────────────────────────────────────────────────────
const TOKENS = 200
const PER_FRAME = 10  // ~600 tokens/s at 60 fps: a fast local model, the case that matters

/** 200 assistant_token events for A, ten per animation frame. */
function stream() {
  for (let i = 0; i < TOKENS; i++) {
    deliver({ type: 'assistant_token', session_id: A, delta: `t${i} ` })
    if ((i + 1) % PER_FRAME === 0) frame()
  }
  frame()  // whatever a batcher still holds lands here
}
const streamed = Array.from({ length: TOKENS }, (_, i) => `t${i} `).join('')

describe('200 tokens streaming into session A', () => {
  it('arrive whole and in order', async () => {
    await mountApp()
    stream()
    expect(useSessionState.getState().get(A).draft).toBe(streamed)
    expect(useSessionState.getState().get(B).draft).toBe('')
  })

  it("render session B's sidebar row zero times", async () => {
    await mountApp()
    stream()
    expect(rowBCommits).toBe(0)
  })

  it('render the sidebar zero times', async () => {
    await mountApp()
    stream()
    expect(commits('sidebar')).toBe(0)
  })

  // Nothing in the bar shows a streamed token: the run light, the context meter and the token total
  // move on session_status / context_usage / token_usage, never on assistant_token.
  it('render the status bar zero times', async () => {
    await mountApp()
    stream()
    expect(commits('statusBar')).toBe(0)
  })

  it("render none of the conversation's existing rows, of any kind", async () => {
    await mountApp()
    stream()
    expect(tally.rows).toBe(0)
    expect(rowRendersByRole(A)).toEqual({})
  })

  it('render the conversation at most once per animation frame', async () => {
    await mountApp()
    stream()
    expect(framesRun).toBe(TOKENS / PER_FRAME + 1)
    expect(commits('conversation')).toBeLessThanOrEqual(framesRun)
    expect(bodies('conversation')).toBeLessThanOrEqual(framesRun)
  })
})

// ── a sub-agent streaming inside A's run ──────────────────────────────────────────────────────────
// During a plan run this is the dominant stream: every token is a sub-agent's, and the orchestrator's
// own draft is deliberately empty. The sub-agent's own row follows it (it subscribes to its live
// fields itself); nothing else in the conversation may render per token.
describe("a sub-agent's 200 tokens streaming inside session A", () => {
  async function delegate() {
    await mountApp()
    deliver({ type: 'delegation_started', session_id: A, id: 'd1', employee: 'worker', role: 'dev',
              task: 'Fix the tokenizer', parent_delegation_id: null, node_id: 'n1' })
    frame()
    zero()
    for (let i = 0; i < TOKENS; i++) {
      deliver({ type: 'assistant_token', session_id: A, delta: `s${i} `, delegation_id: 'd1' })
      if (i % 2) deliver({ type: 'reasoning_token', session_id: A, delta: `r${i} `, delegation_id: 'd1' })
      if ((i + 1) % PER_FRAME === 0) frame()
    }
    frame()
  }

  it('arrive in the sub-agent, not in the conversation', async () => {
    await delegate()
    const a = useSessionState.getState().get(A)
    expect(a.draft).toBe('')
    expect((a.subagentDraft ?? {}).d1).toBe(Array.from({ length: TOKENS }, (_, i) => `s${i} `).join(''))
  })

  it('render the conversation at most once per animation frame', async () => {
    await delegate()
    expect(commits('conversation')).toBeLessThanOrEqual(framesRun)
    expect(bodies('conversation')).toBeLessThanOrEqual(framesRun)
  })

  it('render no row of the conversation — the sub-agent\'s own line updates itself', async () => {
    await delegate()
    expect(rowRendersByRole(A)).toEqual({})
    expect(tally.rows).toBe(0)
  })

  it('render the sidebar, the status bar and B\'s row zero times', async () => {
    await delegate()
    expect(commits('sidebar')).toBe(0)
    expect(commits('statusBar')).toBe(0)
    expect(rowBCommits).toBe(0)
  })
})

// ── the person typing, and the switches around the composer ───────────────────────────────────────
const composerBox = () =>
  screen.getAllByRole('textbox').find((e) => e.tagName === 'TEXTAREA') as HTMLTextAreaElement

describe('the conversation list while the person works the composer', () => {
  it('is not rendered by typing', async () => {
    await mountApp()
    const box = composerBox()
    const text = 'please also cover the edge case where the file is empty'
    for (let i = 1; i <= text.length; i++) fireEvent.change(box, { target: { value: text.slice(0, i) } })
    expect(box.value).toBe(text)
    expect(bodies('conversation')).toBe(0)
    expect(tally.rows).toBe(0)
  })

  it('is not rendered by a composer choice (effort, research, verify)', async () => {
    await mountApp()
    act(() => useComposer.getState().setEffort(A, 'high'))
    act(() => useComposer.getState().setDeepResearch(A, true))
    act(() => useComposer.getState().setVerify(A, true))
    expect(tally.rows).toBe(0)
    expect(rowRenders()).toBe(0)
    expect(bodies('conversation')).toBe(0)
  })

  it('is not rendered by opening and closing the rail', async () => {
    await mountApp()
    act(() => useRail.getState().toggle())
    act(() => useRail.getState().toggle())
    expect(tally.rows).toBe(0)
    expect(rowRenders()).toBe(0)
    // App re-renders for the rail; the memoised pane body does not (M1: removing that memo went unseen).
    expect(bodies('conversation')).toBe(0)
  })
})

// The other direction of the same rule: what happens to B is not a reason to render A's conversation.
describe("session A's conversation while session B changes", () => {
  it("renders none of A's rows when B's status changes", async () => {
    await mountApp()
    deliver({ type: 'session_status', session_id: B, status: 'running' })
    frame()
    deliver({ type: 'session_status', session_id: B, status: 'done' })
    frame()
    expect(tally.rows).toBe(0)
    expect(rowRenders()).toBe(0)
    expect(bodies('conversation')).toBe(0)
  })
})

// The harness itself: a count that can never move proves nothing, so each counter is shown moving
// when the thing it watches really does render.
describe('the counters count', () => {
  it("B's row, when B's status changes", async () => {
    await mountApp()
    deliver({ type: 'session_status', session_id: B, status: 'running' })
    frame()
    expect(rowBCommits).toBeGreaterThan(0)
  })

  it('the conversation, its body and its rows, when a message is added to A', async () => {
    await mountApp()
    act(() => useSessionState.getState().addUserMessage(A, 'one more thing'))
    frame()
    expect(commits('conversation')).toBeGreaterThan(0)
    expect(bodies('conversation')).toBeGreaterThan(0)
    // A new row only: the seeded ones are memoised and their props did not change.
    expect(tally.rows).toBe(0)
    // …and the rows do count when they really re-render: the run ending flips every row's `running`.
    deliver({ type: 'run_finished', session_id: A })
    frame()
    await act(async () => { await vi.advanceTimersByTimeAsync(0) })  // the delivery re-read a finished run makes
    expect(tally.rows).toBe(ROWS / 2)
    // …and the per-row probe sees every kind of row do so, not only the assistant's.
    const byRole = rowRendersByRole(A)
    for (const role of ['user', 'assistant', 'tool', 'subagent', 'lead']) expect(byRole[role]).toBeGreaterThan(0)
    expect(Object.keys(tally.byRow).length).toBeGreaterThanOrEqual(SEEDED)
  })

  it('the status bar, when A\'s context meter moves', async () => {
    await mountApp()
    deliver({ type: 'context_usage', session_id: A, used: 1200, limit: 32000 })
    frame()
    expect(commits('statusBar')).toBeGreaterThan(0)
  })

  it('the sidebar, when a chat is added', async () => {
    await mountApp()
    act(() => useOpenChats.getState().add(chat('sess-C', 'Session C')))
    expect(commits('sidebar')).toBeGreaterThan(0)
  })
})
