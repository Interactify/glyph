// @vitest-environment jsdom
/**
 * A performance change must not change behaviour (A3 final review, I1 and I2). Two things the plan
 * changed underneath the person, each built here as the exact scenario on the whole app:
 *
 *   - I1: App's handlers became stable wrappers that run the LATEST closure. An edit awaits two
 *     network reads before it re-sends, and it re-sent through that stable `onSend` — into whichever
 *     session was open when the reads came back, not the one the edit was made in.
 *   - I2: socket events wait up to one animation frame in a queue; the person's own writes (a sent
 *     message, a note, a truncation) did not. A Send in that gap put the message ABOVE a tool row the
 *     server had sent before it, and the transcript read differently from the database until reload.
 *
 * The app is mounted whole with real stores, fed through its own socket handler, and animation frames
 * are a manual queue — nothing "per frame" runs until the test says a frame has passed.
 */
import { act, cleanup, fireEvent, render, screen } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

const socket = vi.hoisted(() => ({ onEvent: null as null | ((e: unknown) => void) }))
vi.mock('../lib/ws', () => ({
  connect: (onEvent: (e: unknown) => void) => {
    socket.onEvent = onEvent
    return { close: () => {}, send: () => {} }
  },
}))

// Every call is recorded; a test can answer one by name itself (a read it wants to hold open).
const net = vi.hoisted(() => ({
  calls: [] as unknown[][],
  answer: {} as Record<string, (...args: unknown[]) => Promise<unknown>>,
}))
vi.mock('../lib/api', () => ({
  NO_PROJECT_ID: 'no-project',
  api: new Proxy({} as Record<string, unknown>, {
    get: (_t, name: string) => (name === 'screenshotUrl'
      ? () => ''
      : (...args: unknown[]) => {
          net.calls.push([name, ...args])
          return net.answer[name] ? net.answer[name](...args) : Promise.resolve([])
        }),
  }),
}))

HTMLCanvasElement.prototype.getContext = (() => null) as unknown as HTMLCanvasElement['getContext']

import App from '../App'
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

let frames = new Map<number, FrameRequestCallback>()
let frameId = 0
function frame() {
  const due = [...frames.values()]
  frames = new Map()
  act(() => { for (const cb of due) cb(performance.now()) })
}
function deliver(e: Record<string, unknown>) {
  const handler = socket.onEvent
  if (!handler) throw new Error('App never connected its socket')
  act(() => handler(JSON.parse(JSON.stringify(e))))
}

function quiet(store: { setState: (patch: Record<string, unknown>) => void }, ...names: string[]) {
  const patch: Record<string, unknown> = {}
  for (const n of names) patch[n] = vi.fn(async () => ({}))
  store.setState(patch)
}

const A = 'sess-A'
const B = 'sess-B'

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
  useSessionState.getState().rehydrate(A, [
    { kind: 'message', role: 'user', content: 'first question', at: '2026-09-24 10:00:00' },
    { kind: 'message', role: 'assistant', content: 'first answer', at: '2026-09-24 10:00:01' },
  ])
  useSessionState.getState().rehydrate(B, [
    { kind: 'message', role: 'user', content: 'something in B', at: '2026-09-24 10:00:00' },
  ])
  useComposer.setState({ ...COMPOSER_DEFAULTS })
  render(<App />)
  await act(async () => { await new Promise((r) => setTimeout(r, 0)) })
}

beforeEach(() => {
  // App keeps ?project=&session= in the address bar; a previous test's selection must not deep-link the next mount.
  window.history.replaceState(null, '', '/')
  frames = new Map()
  frameId = 0
  vi.stubGlobal('requestAnimationFrame', (cb: FrameRequestCallback) => { frames.set(++frameId, cb); return frameId })
  vi.stubGlobal('cancelAnimationFrame', (id: number) => { frames.delete(id) })
  Object.defineProperty(document, 'hidden', { configurable: true, get: () => false })
  ;(Element.prototype as unknown as { scrollIntoView: unknown }).scrollIntoView = vi.fn()
  net.calls = []
  net.answer = {}
})
afterEach(() => {
  cleanup()
  vi.unstubAllGlobals()
})

const roles = (sid: string) => useSessionState.getState().get(sid).messages.map((m) => `${m.role}:${m.content || m.tool}`)
const enqueued = () => net.calls.filter((c) => c[0] === 'enqueueTask').map((c) => [c[1], c[2]])

describe('I1: an edit is re-sent into the session it was made in', () => {
  it('a switch to B while the edit reads history sends the edit into A, and B is untouched', async () => {
    await mountApp()
    // The history read an edit makes first, held open until the test lets it answer.
    let answer!: (rows: unknown[]) => void
    net.answer.getMessages = () => new Promise((r) => { answer = r })

    fireEvent.click(screen.getByRole('button', { name: 'Edit & re-run' }))
    fireEvent.change(screen.getByDisplayValue('first question'), { target: { value: 'the edited question' } })
    fireEvent.click(screen.getByRole('button', { name: /save & re-run/i }))

    // The person moves to B while the read is in flight.
    await act(async () => { useSessions.getState().select(B) })
    await act(async () => { answer([]) })
    await act(async () => { await new Promise((r) => setTimeout(r, 0)) })

    expect(enqueued()).toEqual([[A, 'the edited question']])
    expect(roles(A)).toEqual(['user:the edited question'])
    expect(roles(B)).toEqual(['user:something in B'])
  })
})

describe('I2: what the person sends lands after what the server sent before it', () => {
  async function send(text: string) {
    const box = await screen.findByRole('textbox', { name: /message to glyph/i })
    fireEvent.change(box, { target: { value: text } })
    fireEvent.keyDown(box, { key: 'Enter' })
  }

  it('a tool call and its result still queued for the frame, then Send: the transcript is in arrival order', async () => {
    await mountApp()
    deliver({ type: 'assistant_token', session_id: A, delta: 'Let me look at the file.' })
    deliver({ type: 'tool_call_start', session_id: A, id: 't1', tool: 'shell', args_raw: '{"command":"ls"}' })
    deliver({ type: 'tool_call_result', session_id: A, id: 't1', tool: 'shell', ok: true, summary: 'listed' })
    // Before the frame that would apply them, the person steers.
    await send('also check the tests')
    frame()
    await act(async () => { await new Promise((r) => setTimeout(r, 0)) })

    expect(roles(A)).toEqual([
      'user:first question',
      'assistant:first answer',
      'thought:Let me look at the file.',
      'tool:shell',
      'user:also check the tests',
    ])
    // …and the screen shows them in that order too.
    const scroller = document.querySelector('[data-conversation-scroll]') as HTMLElement
    const text = scroller.textContent ?? ''
    expect(text.indexOf('Let me look at the file.')).toBeLessThan(text.indexOf('also check the tests'))
  })

  it('a reply completed but still queued, then Send: the reply stays above the next question', async () => {
    await mountApp()
    deliver({ type: 'assistant_token', session_id: A, delta: 'Here is the answer.' })
    deliver({ type: 'assistant_message_complete', session_id: A, content: 'Here is the answer.' })
    await send('a follow-up')
    frame()
    expect(roles(A).slice(-2)).toEqual(['assistant:Here is the answer.', 'user:a follow-up'])
  })

  it('the note a Send writes when its answer comes back lands after the rows queued by then', async () => {
    await mountApp()
    let answer!: (r: unknown) => void
    net.answer.enqueueTask = () => new Promise((r) => { answer = r })
    await send('next task please')
    deliver({ type: 'run_started', session_id: A, task: 'next task please', model: 'qwen' })
    deliver({ type: 'tool_call_start', session_id: A, id: 't2', tool: 'shell', args_raw: '{}' })
    await act(async () => { answer({ answered_during_run: false }) })
    frame()
    expect(roles(A).slice(-3)).toEqual(['user:next task please', 'tool:shell', 'note:Queued as the next task.'])
  })
})
