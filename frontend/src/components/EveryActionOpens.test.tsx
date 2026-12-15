// @vitest-environment jsdom
/**
 * "Når jeg folder en subagent ud, så kan jeg f.eks se actions med shell — men jeg kan ikke se
 * detaljerne. Det gælder faktisk alle actions."
 *
 * A working sub-agent's steps were built from the live rows with the command and the result thrown
 * away, so they could not be opened; a running step read as done; the rail showed raw JSON; the
 * sub-agent tree, the plan's task steps, the cockpit chips and the check pills could not be opened at
 * all. Every one of those now opens onto the same view.
 */
import { describe, it, expect, beforeEach, afterEach, vi } from 'vitest'
import { render, screen, fireEvent, act, within } from '@testing-library/react'
import { useSessionState, EMPTY_SLICE, type Message } from '../store/sessionState'
import { useDelegations } from '../store/delegations'
import { useBlueprint } from '../store/blueprint'
import { useSessions } from '../store/sessions'
import { useScope } from '../store/scope'
import { useBlocked } from '../store/blocked'
import { api } from '../lib/api'
import { Bubble } from './ConversationPane'
import { ActivityRow } from './ActivityRow'
import { DelegationTreePane } from './DelegationTreePane'
import { BlueprintPanel } from './BlueprintPanel'
import { PlanCockpit } from './PlanCockpit'

const noop = { running: false, onEdit: () => {}, onRegenerate: () => {}, onBranch: () => {} }

function feed(ev: any, sid = 's1') {
  useSessionState.getState().handleEvent({ ...ev, session_id: sid })
}

function Row({ sessionId = 's1' }: { sessionId?: string }) {
  const m = useSessionState((s) => s.slices[sessionId]?.messages.find((x) => x.role === 'subagent'))
  return m ? <Bubble {...noop} m={m} sessionId={sessionId} /> : null
}

beforeEach(() => {
  useSessionState.setState({ slices: {} })
  useDelegations.setState({ bySession: {}, openEvents: {}, openError: {} })
})
afterEach(() => { vi.restoreAllMocks(); vi.useRealTimers() })

const openSubagent = async () => { await act(async () => { screen.getAllByRole('button')[0].click() }) }

describe("a working sub-agent's steps", () => {
  it('open onto the command while it runs, and onto the output once it returns', async () => {
    vi.spyOn(api, 'delegationEvents').mockResolvedValue([])
    feed({ type: 'delegation_started', id: 'd1', task: 'Byg kortet' })
    feed({ type: 'tool_call_start', id: 't1', tool: 'shell', delegation_id: 'd1',
           args_raw: JSON.stringify({ command: 'cd ~/web/app && node scripts/build-regions.mjs' }) })
    render(<Row />)
    await openSubagent()

    // Running: it reads as running, not as done — and it opens. (Redesign A2: running is the g-scan
    // band on the row, where it was a pulsing dot; its glyph is never the done ✓.)
    const step = screen.getByText('shell').closest('button')!
    expect(step.className).toContain('g-scan')
    expect(step.querySelector('[data-status-glyph]')!.textContent).not.toBe('✓')
    expect(step.hasAttribute('disabled')).toBe(false)
    fireEvent.click(step)
    expect(screen.getByText('cd ~/web/app && node scripts/build-regions.mjs')).toBeTruthy()
    expect(screen.getByText(/Still running/)).toBeTruthy()

    await act(async () => {
      feed({ type: 'tool_call_result', id: 't1', tool: 'shell', ok: false, summary: 'error', delegation_id: 'd1', ms: 55,
             result: { ok: false, exit_code: 1, stdout: '', stderr: 'BUILD FAILED: expected ~60 theatres, got 81\n',
                       truncated: false, timed_out: false } })
    })
    // Still open on the same step, now with what happened.
    expect(screen.getByText(/BUILD FAILED: expected ~60 theatres, got 81/)).toBeTruthy()
    expect(screen.getByText('exit 1')).toBeTruthy()
    expect(screen.queryByText(/Still running/)).toBeNull()
  })

  it('a step the server has not written yet stays in the list after the server has written others', async () => {
    // One mid-run screenshot flush writes part of the thread; the steps after it used to vanish.
    vi.spyOn(api, 'delegationEvents').mockResolvedValue([
      { kind: 'tool', id: 't1', session_id: 's1', tool: 'browser', ok: 1, ms: 800, has_screenshot: 1,
        args_json: '{"action":"screenshot"}', result_json: '{"ok":true}', summary: '📷 ok', at: '2026-09-15 07:00:00' },
    ] as any)
    feed({ type: 'delegation_started', id: 'd1', task: 'Tjek siden' })
    feed({ type: 'tool_call_start', id: 't1', tool: 'browser', delegation_id: 'd1', args_raw: '{"action":"screenshot"}' })
    feed({ type: 'tool_call_result', id: 't1', tool: 'browser', ok: true, summary: '📷 ok', delegation_id: 'd1', result: { ok: true }, has_screenshot: true })
    feed({ type: 'tool_call_start', id: 't2', tool: 'shell', delegation_id: 'd1', args_raw: '{"command":"npm test"}' })
    feed({ type: 'tool_call_result', id: 't2', tool: 'shell', ok: true, summary: 'exit 0', delegation_id: 'd1',
           result: { ok: true, exit_code: 0, stdout: '12 passed', stderr: '' } })
    render(<Row />)
    await openSubagent()
    await act(async () => { await useDelegations.getState().open('d1') })

    expect(screen.getAllByText('browser').length).toBe(1)     // written and live: one row, not two
    fireEvent.click(screen.getByText('shell'))
    expect(screen.getByText('12 passed')).toBeTruthy()
  })

  it('an opened step stays the step you opened when the list around it changes', async () => {
    let written: any[] = []
    vi.spyOn(api, 'delegationEvents').mockImplementation(async () => written)
    feed({ type: 'delegation_started', id: 'd1', task: 'x' })
    feed({ type: 'tool_call_start', id: 't2', tool: 'shell', delegation_id: 'd1', args_raw: '{"command":"npm run second"}' })
    feed({ type: 'tool_call_result', id: 't2', tool: 'shell', ok: true, summary: 'exit 0', delegation_id: 'd1',
           result: { ok: true, exit_code: 0, stdout: 'second output', stderr: '' } })
    render(<Row />)
    await openSubagent()
    fireEvent.click(screen.getByText('shell'))
    expect(screen.getByText('second output')).toBeTruthy()

    // The server writes an earlier step and a thought — both land BEFORE the one that is open.
    written = [
      { kind: 'tool', id: 't1', session_id: 's1', tool: 'files', ok: 1, args_json: '{"action":"read","path":"a.js"}',
        result_json: '{"ok":true,"content":"first"}', summary: 'ok', at: '2026-09-15 07:00:00' },
      { kind: 'message', id: 'm1', session_id: 's1', role: 'thought', content: 'Now the tests.', at: '2026-09-15 07:00:01' },
    ]
    await act(async () => { await useDelegations.getState().open('d1') })
    expect(screen.getByText('second output')).toBeTruthy()
    expect(screen.queryByText('first')).toBeNull()
  })

  it('a step still running when its sub-agent ended is shown as stopped', async () => {
    vi.spyOn(api, 'delegationEvents').mockResolvedValue([])
    feed({ type: 'delegation_started', id: 'd1', task: 'x' })
    feed({ type: 'tool_call_start', id: 't1', tool: 'shell', delegation_id: 'd1', args_raw: '{"command":"sleep 99"}' })
    feed({ type: 'delegation_complete', id: 'd1', ok: false, status: 'stopped', result: 'Stopped by user.' })
    render(<Row />)
    await openSubagent()
    expect(screen.getByTitle('Stopped before it returned')).toBeTruthy()
    fireEvent.click(screen.getByText('shell'))
    expect(screen.getByText(/Stopped before it returned a result/)).toBeTruthy()
  })

  it("shows what it reported as soon as it finishes, before its thread is written", async () => {
    vi.spyOn(api, 'delegationEvents').mockResolvedValue([])
    feed({ type: 'delegation_started', id: 'd1', task: 'x' })
    feed({ type: 'delegation_complete', id: 'd1', ok: true, status: 'done', result: 'Kortet er bygget.' })
    render(<Row />)
    await openSubagent()
    expect(screen.getByText('Kortet er bygget.')).toBeTruthy()
  })
})

describe("the conversation's own steps", () => {
  it('open while they run, and settle as stopped when the run ends without their result', async () => {
    feed({ type: 'tool_call_start', id: 'c1', tool: 'shell', args_raw: '{"command":"npm run build"}' })
    function Tool() {
      const m = useSessionState((s) => s.slices.s1?.messages.find((x) => x.role === 'tool')) as Message
      return <Bubble {...noop} m={m} sessionId="s1" />
    }
    render(<Tool />)
    fireEvent.click(screen.getByText('shell'))
    expect(screen.getAllByText('npm run build').length).toBe(2)  // the folded line, and the opened command
    await act(async () => { feed({ type: 'run_finished' }) })
    expect(screen.getByTitle('Stopped before it returned')).toBeTruthy()
  })

  it("a sub-agent's failure does not read as the whole session stopping", () => {
    feed({ type: 'run_started', task: 'plan' })
    useSessionState.setState((st) => ({ slices: { ...st.slices, s1: { ...st.slices.s1, running: true } } }))
    feed({ type: 'delegation_started', id: 'd1', task: 'a' })
    feed({ type: 'delegation_started', id: 'd2', task: 'b' })
    feed({ type: 'run_error', message: 'model failed', delegation_id: 'd1' })
    const s = useSessionState.getState().slices.s1
    expect(s.running).toBe(true)
    expect(s.messages.filter((m) => m.role === 'subagent' && m.status === 'running').length).toBe(2)
  })
})

describe('the activity rail', () => {
  it('opens onto the same readable view, not raw JSON', () => {
    render(<ActivityRow sessionId="s1" row={{
      id: 'r1', tool: 'shell', args: '{"command":"echo \\"hi\\"\\nls"}', status: 'done', summary: 'exit 0',
      result: { ok: true, exit_code: 0, stdout: 'hi\nREADME.md', stderr: '' }, ms: 20,
    }} />)
    fireEvent.click(screen.getByText('shell'))
    expect(screen.getByText('Command')).toBeTruthy()
    expect(screen.getByText((_, el) => el?.tagName === 'PRE' && el.textContent === 'echo "hi"\nls')).toBeTruthy()
    expect(screen.getByText((_, el) => el?.tagName === 'PRE' && el.textContent === 'hi\nREADME.md')).toBeTruthy()
  })

  it('shows the screenshot a step took', () => {
    render(<ActivityRow sessionId="s1" row={{
      id: 'shot1', tool: 'browser', args: '{"action":"screenshot"}', status: 'done', summary: '📷 ok',
      result: { ok: true }, hasShot: true,
    }} />)
    fireEvent.click(screen.getByText('browser'))
    const img = screen.getByAltText(/What the page looked like/) as HTMLImageElement
    expect(img.getAttribute('src')).toContain('/api/sessions/s1/screenshots/shot1.png')
  })
})

describe('the sub-agent tree in the rail', () => {
  it("opens a sub-agent's step onto its command and output", async () => {
    vi.spyOn(api, 'listDelegations').mockResolvedValue([
      { id: 'd1', session_id: 's1', employee_id: null, parent_delegation_id: null, title: 'Kortet', status: 'done', result: '' },
    ] as any)
    vi.spyOn(api, 'delegationEvents').mockResolvedValue([
      { kind: 'tool', id: 't1', session_id: 's1', tool: 'shell', ok: 1, ms: 30, summary: 'exit 0',
        args_json: '{"command":"node scripts/check.mjs"}', result_json: '{"ok":true,"exit_code":0,"stdout":"60 theatres","stderr":""}' },
    ] as any)
    render(<DelegationTreePane sessionId="s1" />)
    fireEvent.click(await screen.findByText('Kortet'))
    fireEvent.click(await screen.findByText('shell'))
    expect(screen.getByText('60 theatres')).toBeTruthy()
  })
})

describe('the plan', () => {
  beforeEach(() => {
    vi.stubGlobal('fetch', vi.fn(async () => ({ json: async () => ({}) })) as any)
    useBlueprint.setState({ nodes: [], sessionId: null })
    useSessions.setState({ sessions: [], selectedId: 's1' })
    useScope.setState({ dimensions: [], sessionId: null })
    useBlocked.setState({ pending: [] })
  })
  afterEach(() => { vi.unstubAllGlobals() })

  const node = (id: string, status: string, extra: object = {}) =>
    ({ id, title: `Task ${id}`, status, acceptance: '', interfaces: '', parent: null, children: [], ...extra })

  const running = () => useSessions.setState({ sessions: [{ id: 's1', title: 'T', status: 'running', pinned: false, category: '' } as any], selectedId: 's1' })
  const header = (title: string) => screen.getByRole('button', { name: new RegExp(title) })

  it("the running task shows the steps of the sub-agent linked to it, each one openable", async () => {
    const events = vi.spyOn(api, 'delegationEvents').mockResolvedValue([])
    running()
    // The task still names the PREVIOUS attempt; the server links the one working now to the task.
    useBlueprint.setState({ nodes: [node('a', 'in_progress', { delegation_id: 'old' })] as any, sessionId: 's1' })
    feed({ type: 'activity_phase', phase: 'execute', title: 'Task a', model: 'm', node_id: 'a' })
    feed({ type: 'delegation_started', id: 'now', task: 'Task a', node_id: 'a' })
    feed({ type: 'tool_call_start', id: 't9', tool: 'shell', delegation_id: 'now', args_raw: '{"command":"npm run check"}' })
    await act(async () => { render(<BlueprintPanel />) })
    expect(events).toHaveBeenCalledWith('now')
    expect(events).not.toHaveBeenCalledWith('old')
    expect(useDelegations.getState().openEvents).toEqual({})     // the panel's reads are its own
    fireEvent.click(screen.getByText('shell'))
    expect(screen.getAllByText('npm run check').length).toBe(2)
    // A real button: focusable, and it closes; a plan update does not force it open again.
    const h = header('Task a')
    expect(h.tagName).toBe('BUTTON')
    h.focus()
    expect(document.activeElement).toBe(h)
    fireEvent.click(h)
    expect(screen.queryByText('shell')).toBeNull()
    await act(async () => { useBlueprint.setState({ nodes: [node('a', 'in_progress', { delegation_id: 'old' })] as any }) })
    expect(screen.queryByText('shell')).toBeNull()
  })

  it("while the task is verified, its own steps stay, and the verification's are under their own heading", async () => {
    vi.spyOn(api, 'delegationEvents').mockResolvedValue([])
    running()
    useBlueprint.setState({ nodes: [node('a', 'in_progress')] as any, sessionId: 's1' })
    feed({ type: 'activity_phase', phase: 'execute', title: 'Task a', model: 'm', node_id: 'a' })
    feed({ type: 'delegation_started', id: 'w1', task: 'Task a', node_id: 'a' })
    feed({ type: 'tool_call_start', id: 't1', tool: 'shell', delegation_id: 'w1', args_raw: '{"command":"npm run build-the-map"}' })
    feed({ type: 'tool_call_result', id: 't1', tool: 'shell', ok: true, summary: 'exit 0', delegation_id: 'w1', result: { ok: true, exit_code: 0, stdout: '', stderr: '' } })
    feed({ type: 'delegation_complete', id: 'w1', ok: true, status: 'done', result: 'built' })
    feed({ type: 'activity_phase', phase: 'verify', title: 'Task a', model: 'm', node_id: 'a' })
    feed({ type: 'delegation_started', id: 'verify-1', task: 'Verification', node_id: 'a' })
    feed({ type: 'tool_call_start', id: 'v1', tool: 'files', delegation_id: 'verify-1', args_raw: '{"action":"read","path":"src/app.js"}' })
    await act(async () => { render(<BlueprintPanel />) })
    expect(screen.getByText('npm run build-the-map')).toBeTruthy()            // the worker's step stays
    const heading = screen.getByText(/^Verification/)
    const group = heading.parentElement as HTMLElement
    expect(within(group).getByText('read src/app.js')).toBeTruthy()           // the check's, under its heading
    expect(screen.queryByText(/No steps yet/)).toBeNull()
  })

  it('a worker that got stuck is not followed by a claim that a new attempt is starting', async () => {
    vi.spyOn(api, 'delegationEvents').mockResolvedValue([])
    running()
    useBlueprint.setState({ nodes: [node('a', 'in_progress')] as any, sessionId: 's1' })
    feed({ type: 'activity_phase', phase: 'execute', title: 'Task a', model: 'm', node_id: 'a' })
    feed({ type: 'delegation_started', id: 'w1', task: 'Task a', node_id: 'a' })
    feed({ type: 'tool_call_start', id: 't1', tool: 'shell', delegation_id: 'w1', args_raw: '{"command":"npm test"}' })
    feed({ type: 'delegation_complete', id: 'w1', ok: false, status: 'error', result: 'STUCK' })
    await act(async () => { render(<BlueprintPanel />) })
    await act(async () => { useBlueprint.setState({ nodes: [node('a', 'in_progress', { delegation_id: 'w1' })] as any }) })
    expect(screen.queryByText(/A new attempt is starting/)).toBeNull()
    // …and a real retry does say so, until its worker starts.
    feed({ type: 'activity_phase', phase: 'verify', title: 'Task a', model: 'm', node_id: 'a' })
    await act(async () => { feed({ type: 'activity_phase', phase: 'execute', title: 'Task a', model: 'm', node_id: 'a' }) })
    expect(screen.getByText(/A new attempt is starting/)).toBeTruthy()
    await act(async () => { feed({ type: 'delegation_started', id: 'w2', task: 'Task a', node_id: 'a' }) })
    expect(screen.queryByText(/A new attempt is starting/)).toBeNull()
  })

  it('a sub-agent the conversation started is never shown as a task left in progress', async () => {
    const events = vi.spyOn(api, 'delegationEvents').mockResolvedValue([
      { kind: 'tool', id: 'own1', session_id: 's1', tool: 'files', ok: 1, args_json: '{"action":"write","path":"a.js"}', result_json: '{"ok":true}', summary: 'ok' },
    ] as any)
    running()
    useBlueprint.setState({ nodes: [node('a', 'in_progress', { delegation_id: 'taskOwn' })] as any, sessionId: 's1' })
    feed({ type: 'run_started', task: 'look something up' })
    feed({ type: 'delegation_started', id: 'research', task: 'Look up docs' })
    feed({ type: 'tool_call_start', id: 'r1', tool: 'shell', delegation_id: 'research', args_raw: '{"command":"curl docs"}' })
    await act(async () => { render(<BlueprintPanel />) })
    expect(events).toHaveBeenCalledWith('taskOwn')
    expect(events).not.toHaveBeenCalledWith('research')
    expect(screen.queryByText('curl docs')).toBeNull()
  })

  it('a task with nothing to open does not claim to be a button', () => {
    useSessions.setState({ sessions: [{ id: 's1', title: 'T', status: 'done', pinned: false, category: '' } as any], selectedId: 's1' })
    useBlueprint.setState({ nodes: [node('b', 'todo')] as any, sessionId: 's1' })
    render(<BlueprintPanel />)
    expect(screen.queryByRole('button', { name: /Task b/ })).toBeNull()
  })

  it('a check opens onto what it ran and what it said', () => {
    useSessions.setState({ sessions: [{ id: 's1', title: 'T', status: 'done', pinned: false, category: '' } as any], selectedId: 's1' })
    useBlueprint.setState({ nodes: [node('a', 'done', { check_results: [
      { type: 'command', name: 'npm test', passed: true, output: 'Tests: 12 passed', command: 'npm test -- --run' },
    ] })] as any, sessionId: 's1' })
    render(<BlueprintPanel />)
    fireEvent.click(screen.getByText(/✓ npm test/))
    expect(screen.getByText('npm test -- --run')).toBeTruthy()
    expect(screen.getByText('Tests: 12 passed')).toBeTruthy()
  })

  it('a check the task wrote itself does not read as proof', () => {
    // m5-01 added the script and the manifest entry that ran it; `verify:all` then passed and closed
    // the task. The pill was a plain green tick — true, and still a line that told a lie.
    useBlueprint.setState({ nodes: [node('a', 'done', { check_results: [
      { type: 'command', name: 'npm run verify:all', passed: true, output: '1976 checks',
        command: 'npm run verify:all',
        self_authored: 'its command is defined in package.json, which this task changed' },
      { type: 'command', name: 'npm test', passed: true, output: 'ok', command: 'npm test' },
    ] })] as any, sessionId: 's1' })
    render(<BlueprintPanel />)
    expect(screen.getByText(/✓ npm run verify:all \(its own\)/)).toBeTruthy()
    expect(screen.queryByText(/✓ npm test \(its own\)/)).toBeNull()
    fireEvent.click(screen.getByText(/✓ npm run verify:all/))
    expect(screen.getByText(/not counted as independent proof — its command is defined in package.json/)).toBeTruthy()
  })

  it("a milestone's own verdict says what it is", () => {
    useBlueprint.setState({ nodes: [node('m', 'done', { children: ['a'], check_results: [
      { type: 'verdict', name: 'milestone verdict', passed: false, output: 'AFVIST — terrænet fylder ikke rammen' },
    ] }), node('a', 'done', { parent: 'm' })] as any, sessionId: 's1' })
    render(<BlueprintPanel />)
    fireEvent.click(screen.getByText(/✗ milestone verdict/))
    expect(screen.getByText(/judgement of this milestone's own promise/)).toBeTruthy()
    expect(screen.getByText('AFVIST — terrænet fylder ikke rammen')).toBeTruthy()
  })
})

describe('the cockpit', () => {
  it('an opened chip stays open while newer steps push it out of the last three', async () => {
    useSessionState.setState({ slices: { s1: { ...EMPTY_SLICE, currentActivity: { phase: 'execute', title: 'Map', model: 'q', node_id: 'n1' } } } })
    feed({ type: 'tool_call_start', id: 'c1', tool: 'shell', args_raw: '{"command":"npm run lint"}', delegation_id: 'd1' })
    feed({ type: 'tool_call_result', id: 'c1', tool: 'shell', ok: true, summary: 'exit 0', delegation_id: 'd1', result: { ok: true, exit_code: 0, stdout: 'no problems', stderr: '' } })
    render(<PlanCockpit sessionId="s1" sessionRunning={true} />)
    fireEvent.click(screen.getByText(/✓ shell/))
    expect(screen.getByText('no problems')).toBeTruthy()
    await act(async () => {
      for (const id of ['r1', 'r2', 'r3']) {
        feed({ type: 'tool_call_start', id, tool: 'files', args_raw: '{"action":"read","path":"a.js"}', delegation_id: 'd1' })
        feed({ type: 'tool_call_result', id, tool: 'files', ok: true, summary: 'ok', delegation_id: 'd1', result: { ok: true, content: 'x' } })
      }
    })
    expect(screen.getByText('no problems')).toBeTruthy()
    fireEvent.click(screen.getByText(/✓ shell/))
    expect(screen.queryByText('no problems')).toBeNull()
  })

  it('opening or closing a chip does not reset the file you picked in the file view', async () => {
    useSessionState.setState({ slices: { s1: { ...EMPTY_SLICE, currentActivity: { phase: 'execute', title: 'Map', model: 'q', node_id: 'n1' } } } })
    feed({ type: 'tool_call_start', id: 'c1', tool: 'shell', args_raw: '{"command":"npm run lint"}', delegation_id: 'd1' })
    feed({ type: 'tool_call_result', id: 'c1', tool: 'shell', ok: true, summary: 'exit 0', delegation_id: 'd1', result: { ok: true, exit_code: 0, stdout: 'no problems', stderr: '' } })
    render(<PlanCockpit sessionId="s1" sessionRunning={true} />)
    fireEvent.click(screen.getByText(/✓ shell/))
    await act(async () => {
      feed({ type: 'tool_call_start', id: 'w1', tool: 'files', delegation_id: 'd1', args_raw: JSON.stringify({ action: 'write', path: 'src/alpha.js', content: 'ALPHA_CONTENT' }) })
      feed({ type: 'tool_call_start', id: 'w2', tool: 'files', delegation_id: 'd1', args_raw: JSON.stringify({ action: 'write', path: 'src/beta.js', content: 'BETA_CONTENT' }) })
      for (const id of ['w1', 'w2']) {
        feed({ type: 'tool_call_result', id, tool: 'files', ok: true, summary: 'ok', delegation_id: 'd1', result: { ok: true } })
      }
    })
    expect(screen.getByText('no problems')).toBeTruthy()
    // IdeCockpit is its own chunk (A3 Task 2), so the file view arrives through a lazy boundary.
    expect(await screen.findByText(/BETA_CONTENT/)).toBeTruthy()    // the view follows the latest file…
    fireEvent.click(screen.getByText('alpha.js'))                    // …until you pick one
    expect(screen.getByText(/ALPHA_CONTENT/)).toBeTruthy()
    fireEvent.click(screen.getByText(/✓ shell/))
    expect(screen.queryByText('no problems')).toBeNull()
    expect(screen.getByText(/ALPHA_CONTENT/)).toBeTruthy()
    expect(screen.queryByText(/BETA_CONTENT/)).toBeNull()
  })

  it("a tool chip opens onto its action", () => {
    useSessionState.setState({ slices: { s1: {
      ...EMPTY_SLICE,
      currentActivity: { phase: 'execute', title: 'Map', model: 'q', node_id: 'n1' },
      cockpitLog: [{ logId: 1, kind: 'tool', id: 't1', tool: 'shell', status: 'done', ms: 40, summary: 'exit 0' }],
      activity: [{ id: 't1', tool: 'shell', args: '{"command":"npm run lint"}', status: 'done', summary: 'exit 0',
                   result: { ok: true, exit_code: 0, stdout: 'no problems', stderr: '' } }],
    } } })
    render(<PlanCockpit sessionId="s1" sessionRunning={true} />)
    fireEvent.click(screen.getByText(/✓ shell/))
    const detail = screen.getByText('no problems').closest('[data-action-detail]') as HTMLElement
    expect(within(detail).getByText('npm run lint')).toBeTruthy()
  })
})


describe('what a folded or opened action says', () => {
  it("the rail's folded line says how a failure ended, not only that it did", () => {
    render(<ActivityRow sessionId="s1" row={{
      id: 'e1', tool: 'shell', args: '{"command":"sudo rm -rf assets/x"}', status: 'error',
      summary: "tool 'shell' timed out after 180s",
    }} />)
    expect(screen.getByText('sudo rm -rf assets/x')).toBeTruthy()
    const reason = screen.getByText("tool 'shell' timed out after 180s")
    // On the second line: the first, 256px wide, has no room for it beside the tool and its target.
    expect(reason.closest('button')).toBeNull()
    expect(screen.getByRole('button', { name: /failed/ })).toBeTruthy()
  })

  it("a finished sub-agent's report shows once, before and after its thread is written", async () => {
    const REPORT = 'Kortet er bygget, og testene er grønne.'
    let written: any[] = []
    vi.spyOn(api, 'delegationEvents').mockImplementation(async () => written)
    feed({ type: 'delegation_started', id: 'd1', task: 'x' })
    feed({ type: 'delegation_complete', id: 'd1', ok: true, status: 'done', result: REPORT })
    render(<Row />)
    await openSubagent()
    expect(screen.getAllByText(REPORT).length).toBe(1)
    written = [{ kind: 'message', id: 'm1', session_id: 's1', role: 'assistant', content: '\n\n' + REPORT }]
    await act(async () => { await useDelegations.getState().open('d1') })
    expect(screen.getAllByText(REPORT).length).toBe(1)
  })
})
