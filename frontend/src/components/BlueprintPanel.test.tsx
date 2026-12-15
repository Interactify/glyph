// @vitest-environment jsdom
/**
 * BlueprintPanel — honest plan progress tests
 *
 * Core regression: a finished session run-status ("done") must NOT make the plan
 * look complete while nodes remain. The Run step is 'done' ONLY when every node
 * (leaf AND parent) is done. The counter shows done/total across ALL nodes.
 */
import { describe, it, expect, beforeEach, vi } from 'vitest'
import { render, screen, fireEvent, waitFor, within } from '@testing-library/react'
import { BlueprintPanel } from './BlueprintPanel'
import { api } from '../lib/api'
import { useQueue } from '../store/queue'
import { useBlueprint } from '../store/blueprint'
import { useSessions } from '../store/sessions'
import { useScope } from '../store/scope'
import { useBlocked } from '../store/blocked'
import { useToasts } from '../store/toasts'
import { useComponents } from '../store/components'
import type { BlueprintNode } from '../lib/blueprintTree'

// Stub fetch so API calls don't fail
beforeEach(() => {
  vi.stubGlobal('fetch', vi.fn(async () => ({ json: async () => ({}) })) as any)
  // Reset all stores before each test
  useBlueprint.setState({ nodes: [], plan: {}, sessionId: null } as any)
  useSessions.setState({ sessions: [], selectedId: 'sess-1' })
  useScope.setState({ dimensions: [], ledger: { active: false, confirmed: false }, sessionId: null })
  useBlocked.setState({ pending: [] })
  useQueue.setState({ items: [], pauseAfterTask: [] })
  useComponents.setState({ components: [] } as any)
})

function node(id: string, status: string, children: string[] = []): BlueprintNode {
  return { id, title: `Task ${id}`, status, acceptance: '', interfaces: '', parent: null, children }
}

// Helper: get the Run step element (step 3) by looking for its label
function getRunStepLabel() {
  return screen.getByText('Run')
}

// Helper: find the counter shown next to the Run step
// The counter is a sibling span near the "Run" text
function findRunCounter(container: HTMLElement): string | null {
  const runEl = container.querySelector('[class*="tabular-nums"]')
  return runEl ? runEl.textContent : null
}

describe('BlueprintPanel — honest plan progress', () => {
  it('shows a done/total counter of the tasks when plan has mixed statuses', () => {
    // Session is "done" (run finished) but 1 node is still todo
    useSessions.setState({
      sessions: [{ id: 'sess-1', title: 'Test', status: 'done', pinned: false, category: '' } as any],
      selectedId: 'sess-1',
    })
    useBlueprint.setState({
      nodes: [node('a', 'done'), node('b', 'done'), node('c', 'todo')],
      sessionId: 'sess-1',
    })

    const { container } = render(<BlueprintPanel />)

    // Counter must show "2 / 3" (2 done out of 3 total)
    const counter = findRunCounter(container)
    expect(counter).not.toBeNull()
    expect(counter).toMatch(/2\s*\/\s*3/)
  })

  it('Run step is NOT done when session is done but tasks remain', () => {
    // The core defect: session "done" + remaining todos → Run step must be active, not done
    useSessions.setState({
      sessions: [{ id: 'sess-1', title: 'Test', status: 'done', pinned: false, category: '' } as any],
      selectedId: 'sess-1',
    })
    // 2 done + 1 todo — like the GTA scenario (parent phases still todo after session done)
    useBlueprint.setState({
      nodes: [node('a', 'done'), node('b', 'done'), node('c', 'todo')],
      sessionId: 'sess-1',
    })

    const { container } = render(<BlueprintPanel />)

    // The Run step circle (step 3) should NOT have the success-bg (done) styling.
    // We check: the "Done ✓" footer text (shown only when phase==='done') must NOT appear.
    const doneFooter = container.querySelector('[style*="--success"]')
    // "Done ✓" spans are success-colored — but we need to make sure it's NOT the footer done state
    // The simplest check: the footer "Done ✓" text must not be present
    expect(screen.queryByText('Done ✓')).toBeNull()

    // And the guide text must NOT say "All tasks complete"
    expect(screen.queryByText('All tasks complete')).toBeNull()
  })

  it('a blocked plan ALWAYS offers a Run plan escape (never a dead-end)', () => {
    // Regression: a stale/expired blocked decision must never lock the plan with no way forward.
    useSessions.setState({
      sessions: [{ id: 'sess-1', title: 'Test', status: 'blocked', pinned: false, category: '' } as any],
      selectedId: 'sess-1',
    })
    useBlueprint.setState({
      nodes: [node('a', 'done'), node('b', 'blocked')],
      sessionId: 'sess-1',
    })
    useBlocked.setState({ pending: [{ id: 'bk1', task_id: 'b', title: 'Task b', feedback: 'stuck' }] })

    render(<BlueprintPanel />)

    // The blocked phase shows the decision prompt AND a Run plan escape that re-runs (reviving blocked
    // leaves on the backend) so the plan can always move again.
    expect(screen.getByText('Waiting for your decision')).toBeTruthy()
    expect(screen.getAllByText('Run plan').length).toBeGreaterThan(0)
  })

  it('a milestone handed over at its cap does not hide the decision a blocked task is waiting on', () => {
    useSessions.setState({
      sessions: [{ id: 'sess-1', title: 'Test', status: 'blocked', pinned: false, category: '' } as any],
      selectedId: 'sess-1',
    })
    useBlueprint.setState({
      nodes: [
        { ...node('m1', 'done', ['a']), title: 'Milestone 1',
          check_results: [{ name: 'milestone verdict', type: 'verdict', container: true, passed: false, output: 'AFVIST' }] },
        { ...node('a', 'done'), parent: 'm1' },
        node('b', 'blocked'),
      ],
      sessionId: 'sess-1',
    })
    useBlocked.setState({ pending: [{ id: 'bk1', task_id: 'b', title: 'Task b', feedback: 'stuck' }] })

    render(<BlueprintPanel />)

    expect(screen.queryByText(/Every task is done/)).toBeNull()
    expect(screen.getByText(/Waiting for your decision/)).toBeTruthy()
    expect(screen.getByText(/'Milestone 1' does not hold/)).toBeTruthy()
  })

  it('a milestone nobody could judge is not Done, and Run plan is there to judge it again', () => {
    useSessions.setState({
      sessions: [{ id: 'sess-1', title: 'Test', status: 'blocked', pinned: false, category: '' } as any],
      selectedId: 'sess-1',
    })
    useBlueprint.setState({
      nodes: [
        { ...node('m1', 'done', ['a']), title: 'Milestone 1', unjudged: 'its judge gave no verdict, twice' },
        { ...node('a', 'done'), parent: 'm1' },
      ],
      sessionId: 'sess-1',
    })

    render(<BlueprintPanel />)

    expect(screen.queryByText('Done ✓')).toBeNull()
    expect(screen.getByText(/'Milestone 1' has not been judged yet/)).toBeTruthy()
    expect(screen.getAllByText('Run plan').length).toBeGreaterThan(0)
  })

  it('a plan waiting in the queue to run offers no second Run plan', () => {
    // The engine queued the milestone's next round; pressing Run plan here queued the plan twice.
    useSessions.setState({
      sessions: [{ id: 'sess-1', title: 'Test', status: 'queued', pinned: false, category: '' } as any],
      selectedId: 'sess-1',
    })
    useQueue.setState({ items: [{ session_id: 'sess-1', title: 'Test', status: 'queued', project_id: 'p', project: 'P' }] })
    useBlueprint.setState({
      nodes: [{ ...node('m1', 'todo', ['a', 'm1-fix-1']), title: 'Milestone 1' },
        { ...node('a', 'done'), parent: 'm1' }, { ...node('m1-fix-1', 'todo'), parent: 'm1', fix_for: 'm1' }],
      sessionId: 'sess-1',
    })

    render(<BlueprintPanel />)

    expect(screen.queryByText('Run plan')).toBeNull()
    expect(screen.getByText('Queued…')).toBeTruthy()
  })

  it("another session's queued work does not make this plan read Queued…", () => {
    useSessions.setState({
      sessions: [{ id: 'sess-1', title: 'Test', status: 'queued', pinned: false, category: '' } as any],
      selectedId: 'sess-1',
    })
    useQueue.setState({ items: [{ session_id: 'sess-2', title: 'Other', status: 'running', project_id: 'p', project: 'P' }] })
    useBlueprint.setState({ nodes: [node('a', 'todo')], sessionId: 'sess-1' })

    render(<BlueprintPanel />)

    expect(screen.queryByText('Queued…')).toBeNull()
    expect(screen.getAllByText('Run plan').length).toBeGreaterThan(0)
  })

  it('the Run step is not green over a milestone that does not hold', () => {
    useSessions.setState({
      sessions: [{ id: 'sess-1', title: 'Test', status: 'blocked', pinned: false, category: '' } as any],
      selectedId: 'sess-1',
    })
    useBlueprint.setState({
      nodes: [
        { ...node('m1', 'done', ['a']), title: 'Milestone 1', fix_rounds: 2,
          check_results: [{ name: 'milestone verdict', type: 'verdict', container: true, passed: false, output: 'AFVIST' }] },
        { ...node('a', 'done'), parent: 'm1' },
      ],
      sessionId: 'sess-1',
    })

    render(<BlueprintPanel />)

    expect(getRunStepLabel().style.color).not.toBe('var(--success)')
  })

  it('a press that was not queued says so and keeps the decision cards', async () => {
    useSessions.setState({
      sessions: [{ id: 'sess-1', title: 'Test', status: 'blocked', pinned: false, category: '' } as any],
      selectedId: 'sess-1',
    })
    useBlueprint.setState({ nodes: [node('a', 'done'), node('b', 'blocked')], sessionId: 'sess-1' })
    useBlocked.setState({ pending: [{ id: 'bk1', task_id: 'b', title: 'Task b', feedback: 'stuck' }] })
    const spy = vi.spyOn(api, 'runPlan').mockResolvedValue({ ok: true, already_queued: true })
    const toast = vi.spyOn(useToasts.getState(), 'push')

    render(<BlueprintPanel />)
    fireEvent.click(screen.getAllByText('Run plan')[0])

    await waitFor(() => expect(spy).toHaveBeenCalled())
    await waitFor(() => expect(toast).toHaveBeenCalledWith('This plan is already queued to run', 'info'))
    expect(useBlocked.getState().pending.length).toBe(1)
    spy.mockRestore()
    toast.mockRestore()
  })

  it('the Run step is not green while the plan still runs, every task done or not', () => {
    useSessions.setState({
      sessions: [{ id: 'sess-1', title: 'Test', status: 'running', pinned: false, category: '' } as any],
      selectedId: 'sess-1',
    })
    useBlueprint.setState({
      nodes: [{ ...node('m1', 'done', ['a']), title: 'Milestone 1' }, { ...node('a', 'done'), parent: 'm1' }],
      sessionId: 'sess-1',
    })
    render(<BlueprintPanel />)
    expect(getRunStepLabel().style.color).not.toBe('var(--success)')
  })

  it('a plan that finished without its deliverable is not Done, and says what is missing', () => {
    useSessions.setState({
      sessions: [{ id: 'sess-1', title: 'Test', status: 'blocked', pinned: false, category: '' } as any],
      selectedId: 'sess-1',
    })
    useBlueprint.setState({
      nodes: [node('a', 'done')], sessionId: 'sess-1',
      plan: { census: { ok: false, reason: 'nothing was produced', missing: ['src/terrain.js'] } },
    } as any)
    render(<BlueprintPanel />)
    expect(screen.queryByText('Done ✓')).toBeNull()
    expect(screen.getByText(/finished without its deliverable — missing src\/terrain.js/)).toBeTruthy()
    expect(screen.queryByText(/waiting for your decision/i)).toBeNull()
    expect(screen.getAllByText('Run plan').length).toBeGreaterThan(0)
  })

  it('a queued status with nothing in the queue is not stuck at Queued…', () => {
    // Removed from the Queue panel: the engine leaves the status "queued".
    useSessions.setState({
      sessions: [{ id: 'sess-1', title: 'Test', status: 'queued', pinned: false, category: '' } as any],
      selectedId: 'sess-1',
    })
    useQueue.setState({ items: [] })
    useBlueprint.setState({ nodes: [node('a', 'todo')], sessionId: 'sess-1' })

    render(<BlueprintPanel />)

    expect(screen.queryByText('Queued…')).toBeNull()
    expect(screen.getAllByText('Run plan').length).toBeGreaterThan(0)
  })

  it('Run step IS done when all nodes are done', () => {
    useSessions.setState({
      sessions: [{ id: 'sess-1', title: 'Test', status: 'done', pinned: false, category: '' } as any],
      selectedId: 'sess-1',
    })
    // All 3 nodes done — including parent (after T1 backend rollup)
    useBlueprint.setState({
      nodes: [
        { ...node('root', 'done', ['a', 'b']), parent: null },
        { ...node('a', 'done'), parent: 'root' },
        { ...node('b', 'done'), parent: 'root' },
      ],
      sessionId: 'sess-1',
    })

    const { container } = render(<BlueprintPanel />)

    // Counter shows 2/2 — the two tasks; the root holds them and is not a task of its own
    const counter = findRunCounter(container)
    expect(counter).not.toBeNull()
    expect(counter).toMatch(/2\s*\/\s*2/)

    // "Done ✓" footer shown
    expect(screen.getByText('Done ✓')).toBeTruthy()

    // Guide text says "All tasks complete"
    expect(screen.getByText('All tasks complete')).toBeTruthy()
  })

  it('session done + parent node still todo: the tasks read 2/2, but the plan is NOT "All tasks complete"', () => {
    // Reproduces the exact GTA defect: leaves are done, parent stays todo (pre-T1 scenario),
    // session status is "done". Must NOT show "All tasks complete".
    useSessions.setState({
      sessions: [{ id: 'sess-1', title: 'Test', status: 'done', pinned: false, category: '' } as any],
      selectedId: 'sess-1',
    })
    useBlueprint.setState({
      nodes: [
        { ...node('root', 'todo', ['a', 'b']), parent: null },
        { ...node('a', 'done'), parent: 'root' },
        { ...node('b', 'done'), parent: 'root' },
      ],
      sessionId: 'sess-1',
    })

    const { container } = render(<BlueprintPanel />)

    const counter = findRunCounter(container)
    // Both tasks are done, and the counter says so. Whether the PLAN is done is asked of every node —
    // the parent the rollup has not reached keeps it open — so the counter and completeness are
    // separate questions (planProgress.ts).
    expect(counter).toMatch(/2\s*\/\s*2/)

    // Must not be done
    expect(screen.queryByText('Done ✓')).toBeNull()
    expect(screen.queryByText('All tasks complete')).toBeNull()
  })

  it('empty state: "Plan this task" enqueues with force_skill "plan-task"', async () => {
    // No nodes → empty state renders the two options (plan a task / build a project).
    useSessions.setState({
      sessions: [{ id: 'sess-1', title: 'Test', status: 'idle', pinned: false, category: '' } as any],
      selectedId: 'sess-1',
    })
    useBlueprint.setState({ nodes: [], sessionId: 'sess-1' })

    const spy = vi.spyOn(api, 'enqueueTask').mockResolvedValue(undefined as any)

    render(<BlueprintPanel />)

    // Type a task into the primary input and click "Plan this task"
    const input = screen.getByPlaceholderText(/Fix all the parse errors/i)
    fireEvent.change(input, { target: { value: 'fix all the parse errors' } })
    fireEvent.click(screen.getByRole('button', { name: /Plan this task/i }))

    expect(spy).toHaveBeenCalledTimes(1)
    const args = spy.mock.calls[0]
    // (sessionId, text, reasoningEffort, deepResearch, depth, verify, forceSkill)
    expect(args[0]).toBe('sess-1')
    expect(args[1]).toBe('fix all the parse errors')
    expect(args[6]).toBe('plan-task')

    spy.mockRestore()
  })

  it('shows "Run plan" button when plan exists but session is not running (plan_ready phase)', () => {
    useSessions.setState({
      sessions: [{ id: 'sess-1', title: 'Test', status: 'idle', pinned: false, category: '' } as any],
      selectedId: 'sess-1',
    })
    useBlueprint.setState({
      nodes: [node('a', 'todo'), node('b', 'todo')],
      sessionId: 'sess-1',
    })

    render(<BlueprintPanel />)
    expect(screen.getByRole('button', { name: /Run plan/i })).toBeTruthy()
  })
})

describe('BlueprintPanel — the plan review gate', () => {
  it('a rejected review shows the problems, Continue, and Run anyway behind override', async () => {
    useScope.setState({
      dimensions: Array.from({ length: 8 }, (_, i) => ({
        key: `k${i}`, label: `K${i}`, status: 'covered', value: 'x',
      })) as any,
      sessionId: 'sess-1',
    })
    useBlueprint.setState({ nodes: [node('only', 'todo')], sessionId: 'sess-1' })
    const review = {
      ok: false,
      problems: [{ code: 'degenerate-tree', severity: 'error', message: 'That is not a plan for a project.' }],
    }
    const planReview = vi.spyOn(api, 'planReview').mockResolvedValue({ ok: true, review } as any)
    const runPlan = vi.spyOn(api, 'runPlan').mockResolvedValue({ ok: true } as any)

    render(<BlueprintPanel />)
    expect(await screen.findByText(/not a plan for a project/)).toBeTruthy()
    expect(planReview).toHaveBeenCalledWith('sess-1')
    expect(screen.queryByText('Run plan')).toBeNull()          // the default run button is gone

    fireEvent.click(screen.getByText('Run anyway'))
    await vi.waitFor(() => expect(runPlan).toHaveBeenCalledWith('sess-1', true))
    planReview.mockRestore(); runPlan.mockRestore()
  })

  it('a passing review keeps the plain Run plan button', async () => {
    useScope.setState({
      dimensions: [{ key: 'k', label: 'K', status: 'covered', value: 'x' }] as any,
      sessionId: 'sess-1',
    })
    useBlueprint.setState({ nodes: [node('a', 'todo'), node('b', 'todo')], sessionId: 'sess-1' })
    const planReview = vi.spyOn(api, 'planReview')
      .mockResolvedValue({ ok: true, review: { ok: true, problems: [] } } as any)

    render(<BlueprintPanel />)
    expect(await screen.findByText('Run plan')).toBeTruthy()
    expect(screen.queryByText('Run anyway')).toBeNull()
    planReview.mockRestore()
  })

  it('a confirmed requirements ledger with no dimensions drafted yet offers Continue, not "No plan yet"', async () => {
    // Session 41c73286: the person confirmed 70 requirements, the run ended, and the eight
    // dimensions are drafted only when the next phase starts — so the tab read 0/8, said
    // "No plan yet" and had no Continue to press.
    const enqueue = vi.spyOn(api, 'enqueueTask').mockResolvedValue({} as any)
    useScope.setState({
      dimensions: Array.from({ length: 8 }, (_, i) => ({ key: `k${i}`, label: `K${i}`, status: 'missing', value: '' })) as any,
      ledger: { active: true, confirmed: true },
      sessionId: 'sess-1',
    })
    useBlueprint.setState({ nodes: [], plan: {}, sessionId: 'sess-1' })
    render(<BlueprintPanel />)
    expect(screen.queryByText('No plan yet')).toBeNull()
    expect(screen.getByText('The task tree is next')).toBeTruthy()
    expect(screen.queryByText(/^Missing:/)).toBeNull()       // the ledger, not the dimensions, is open
    fireEvent.click(screen.getByRole('button', { name: 'Continue' }))
    await vi.waitFor(() => expect(enqueue).toHaveBeenCalled())
    expect(enqueue.mock.calls.at(-1)?.[1]).toBe('Continue the project build.')
    expect(enqueue.mock.calls.at(-1)?.[6]).toBe('project-build')
  })

  it('every project-build phase collapses into one stable "Continue" control, never four', async () => {
    // The four old phase-named buttons (Continue scoping / Draw the components / Generate plan /
    // Continue planning) all sent the same neutral text — one action wearing four names. Whatever
    // phase is showing, at most one control may send it, and its label must not vary by phase.
    const enqueue = vi.spyOn(api, 'enqueueTask').mockResolvedValue({} as any)

    // scoping: some dimensions filled, not all
    useScope.setState({
      dimensions: [
        { key: 'k0', label: 'K0', status: 'covered', value: 'x' },
        { key: 'k1', label: 'K1', status: 'todo', value: '' },
      ] as any,
      sessionId: 'sess-1',
    })
    useBlueprint.setState({ nodes: [], plan: {}, sessionId: 'sess-1' })
    let view = render(<BlueprintPanel />)
    expect(screen.getAllByRole('button', { name: 'Continue' })).toHaveLength(1)
    fireEvent.click(screen.getByRole('button', { name: 'Continue' }))
    await vi.waitFor(() => expect(enqueue).toHaveBeenCalled())
    expect(enqueue.mock.calls.at(-1)?.[1]).toBe('Continue the project build.')
    expect(enqueue.mock.calls.at(-1)?.[6]).toBe('project-build')
    view.unmount()

    // components: scope complete, components not yet drawn
    useScope.setState({
      dimensions: Array.from({ length: 8 }, (_, i) => ({
        key: `k${i}`, label: `K${i}`, status: 'covered', value: 'x',
      })) as any,
      sessionId: 'sess-1',
    })
    view = render(<BlueprintPanel />)
    expect(screen.getAllByRole('button', { name: 'Continue' })).toHaveLength(1)
    view.unmount()

    // scope_done: components drawn, tree not written yet
    useComponents.setState({
      components: [{ id: 'c1', name: 'C', purpose: '', paths: [], generated: [], depends_on: [],
        kind: 'normal', contract_hash: '', derived: false, source: 'declared' }],
    } as any)
    view = render(<BlueprintPanel />)
    expect(screen.getAllByRole('button', { name: 'Continue' })).toHaveLength(1)
    view.unmount()

    // plan_ready with a rejected review: Continue sits beside Run anyway, not Run plan
    useBlueprint.setState({ nodes: [node('only', 'todo')], sessionId: 'sess-1' })
    const review = {
      ok: false,
      problems: [{ code: 'degenerate-tree', severity: 'error', message: 'That is not a plan for a project.' }],
    }
    const planReview = vi.spyOn(api, 'planReview').mockResolvedValue({ ok: true, review } as any)
    view = render(<BlueprintPanel />)
    expect(await screen.findAllByRole('button', { name: 'Continue' })).toHaveLength(1)
    expect(screen.getByText('Run anyway')).toBeTruthy()
    expect(screen.queryByText('Run plan')).toBeNull()
    view.unmount()
    planReview.mockRestore()

    enqueue.mockRestore()
  })
})

describe('BlueprintPanel — pausing a plan at a task boundary', () => {
  it('offers the pause while a plan runs, and arms it for THAT session', async () => {
    // A plan run walks the whole tree inside one queue item, so the queue's own pause cannot reach
    // it — and pausing the queue would stop everything else you might want to start meanwhile.
    const armed: string[] = []
    vi.spyOn(api, 'armPauseAfterTask').mockImplementation(async (id: string) => {
      armed.push(id)
      return { ok: true, armed: true }
    })
    useSessions.setState({
      sessions: [{ id: 'sess-1', title: 'T', status: 'running', pinned: false, category: '' } as any],
      selectedId: 'sess-1',
    })
    useBlueprint.setState({ nodes: [node('a', 'done'), node('b', 'in_progress')], sessionId: 'sess-1' })
    useQueue.setState({ items: [], paused: false, pauseAfterTask: [] })

    render(<BlueprintPanel />)
    const btn = screen.getByRole('button', { name: /Pause after this task/i })
    fireEvent.click(btn)
    await waitFor(() => expect(armed).toEqual(['sess-1']))
  })

  it('shows the armed state so the request is not invisible', () => {
    useSessions.setState({
      sessions: [{ id: 'sess-1', title: 'T', status: 'running', pinned: false, category: '' } as any],
      selectedId: 'sess-1',
    })
    useBlueprint.setState({ nodes: [node('a', 'in_progress')], sessionId: 'sess-1' })
    useQueue.setState({ items: [], paused: false, pauseAfterTask: ['sess-1'] })

    render(<BlueprintPanel />)
    expect(screen.getByRole('button', { name: /Pausing after this task/i })).toBeTruthy()
  })

  it('does not offer it when no plan is running', () => {
    useSessions.setState({
      sessions: [{ id: 'sess-1', title: 'T', status: 'done', pinned: false, category: '' } as any],
      selectedId: 'sess-1',
    })
    useBlueprint.setState({ nodes: [node('a', 'done')], sessionId: 'sess-1' })
    useQueue.setState({ items: [], paused: false, pauseAfterTask: [] })

    render(<BlueprintPanel />)
    expect(screen.queryByRole('button', { name: /Pause after this task/i })).toBeNull()
  })
})

describe('BlueprintPanel — the pause is not offered where it cannot work', () => {
  it('is hidden for a running session with no plan at all', () => {
    // `phase === 'running'` comes from the session status alone, so a scope turn, a components turn
    // and an ordinary chat all reach it — none of which run `execute_plan`. Arming there promised a
    // pause that could never happen.
    useSessions.setState({
      sessions: [{ id: 'sess-1', title: 'T', status: 'running', pinned: false, category: '' } as any],
      selectedId: 'sess-1',
    })
    useBlueprint.setState({ nodes: [], sessionId: 'sess-1' })
    useQueue.setState({ items: [], paused: false, pauseAfterTask: [] })

    render(<BlueprintPanel />)
    expect(screen.queryByRole('button', { name: /Pause after this task/i })).toBeNull()
  })

  it('is hidden when a plan exists but no task is running', () => {
    useSessions.setState({
      sessions: [{ id: 'sess-1', title: 'T', status: 'running', pinned: false, category: '' } as any],
      selectedId: 'sess-1',
    })
    useBlueprint.setState({ nodes: [node('a', 'todo'), node('b', 'todo')], sessionId: 'sess-1' })
    useQueue.setState({ items: [], paused: false, pauseAfterTask: [] })

    render(<BlueprintPanel />)
    expect(screen.queryByRole('button', { name: /Pause after this task/i })).toBeNull()
  })
})

describe('BlueprintPanel — putting one task back in line', () => {
  it('offers Reset on a blocked task and puts just that one back to todo', async () => {
    const reset = vi.spyOn(api, 'resetTask').mockResolvedValue({ ok: true, status: 'todo' } as any)
    const load = vi.spyOn(useBlueprint.getState(), 'load').mockResolvedValue(undefined)
    useSessions.setState({
      sessions: [{ id: 'sess-1', title: 'T', status: 'done', pinned: false, category: '' } as any],
      selectedId: 'sess-1',
    })
    useBlueprint.setState({ nodes: [node('a', 'blocked'), node('b', 'todo')], sessionId: 'sess-1' })

    render(<BlueprintPanel />)
    fireEvent.click(screen.getByRole('button', { name: 'Reset' }))

    await waitFor(() => expect(reset).toHaveBeenCalledWith('sess-1', 'a'))
    await waitFor(() => expect(load).toHaveBeenCalledWith('sess-1'))
    reset.mockRestore()
    load.mockRestore()
  })

  it('offers Reset on a finished task too — redoing one step must not mean re-running the plan', () => {
    useSessions.setState({
      sessions: [{ id: 'sess-1', title: 'T', status: 'done', pinned: false, category: '' } as any],
      selectedId: 'sess-1',
    })
    useBlueprint.setState({ nodes: [node('a', 'done')], sessionId: 'sess-1' })

    render(<BlueprintPanel />)
    expect(screen.getByRole('button', { name: 'Reset' })).toBeTruthy()
  })

  it('does not offer Reset for a task that is already waiting, or one running right now', () => {
    useSessions.setState({
      sessions: [{ id: 'sess-1', title: 'T', status: 'running', pinned: false, category: '' } as any],
      selectedId: 'sess-1',
    })
    useBlueprint.setState({ nodes: [node('a', 'todo'), node('b', 'in_progress')], sessionId: 'sess-1' })

    render(<BlueprintPanel />)
    expect(screen.queryByRole('button', { name: 'Reset' })).toBeNull()
  })

  it('offers Reset on a task left in_progress by a run that is no longer going', () => {
    // The case this was first shipped without, and a user hit it within the hour: Glyph was
    // restarted mid-task, so the node still says in_progress while nothing is running. Reset is
    // exactly the way out, and it was the one status the button refused to appear on. The server
    // has always allowed it — it only refuses while the SESSION is running.
    useSessions.setState({
      sessions: [{ id: 'sess-1', title: 'T', status: 'error', pinned: false, category: '' } as any],
      selectedId: 'sess-1',
    })
    useBlueprint.setState({ nodes: [node('a', 'in_progress')], sessionId: 'sess-1' })

    render(<BlueprintPanel />)
    expect(screen.getByRole('button', { name: 'Reset' })).toBeTruthy()
  })
})

describe('BlueprintPanel — a check that could not run', () => {
  it('reads as a warning with its reason, not as a red failure', () => {
    useSessions.setState({
      sessions: [{ id: 'sess-1', title: 'T', status: 'done', pinned: false, category: '' } as any],
      selectedId: 'sess-1',
    })
    useBlueprint.setState({
      nodes: [{
        ...node('a', 'done'),
        check_results: [
          { type: 'command', name: 'build', passed: true, output: '' },
          { type: 'command', name: 'roster', passed: null, output: 'SyntaxError',
            broken: 'the check loads `countries.geojson` with require()' },
          { type: 'command', name: 'npm test', passed: null, output: '(skipped: no baseline)' },
        ],
      }],
      sessionId: 'sess-1',
    })

    render(<BlueprintPanel />)
    const broken = screen.getByText(/roster could not run/)
    expect(broken.textContent).toContain('⚠')
    expect(broken.getAttribute('title')).toContain('Not counted against the task')
    expect(broken.getAttribute('title')).toContain('countries.geojson')
    expect(screen.getByText(/npm test/).textContent).toContain('~')
    expect(screen.queryByText(/✗/)).toBeNull()
    // the colour is the claim: neither pill may wear the failure red (jsdom keeps the var() text)
    const skipped = screen.getByText(/npm test/)
    expect(broken.getAttribute('style')).toContain('--warning')
    expect(broken.getAttribute('style')).not.toContain('--danger')
    expect(skipped.getAttribute('style')).not.toContain('--danger')
  })
})

describe('BlueprintPanel — a check that is not proof of this task\'s work', () => {
  it('says where it ran and why it did not count, never that the task wrote it', () => {
    useSessions.setState({
      sessions: [{ id: 'sess-1', title: 'T', status: 'done', pinned: false, category: '' } as any],
      selectedId: 'sess-1',
    })
    useBlueprint.setState({
      nodes: [{
        ...node('a', 'done'),
        check_results: [
          { type: 'command', name: 'acceptance: sh tool.sh', passed: true, output: '',
            not_the_work: 'ran in render, which this task did not change' },
          { type: 'command', name: 'npm test', passed: true, output: '',
            self_authored: 'its command is defined in package.json, which this task changed' },
          { type: 'command', name: 'acceptance: node q.js', passed: null, output: '', unjudged: true,
            broken: 'it runs q.js, which is in none of the project\'s repositories' },
        ],
      }],
      sessionId: 'sess-1',
    })

    render(<BlueprintPanel />)
    const elsewhere = screen.getByText(/acceptance: sh tool\.sh/)
    expect(elsewhere.textContent).toContain('(not proof)')
    expect(elsewhere.textContent).not.toContain('its own')
    expect(elsewhere.getAttribute('title')).toBe(
      "ran in render, which this task did not change — not counted as proof of this task's work")
    fireEvent.click(elsewhere)
    expect(screen.getByText(/not counted as proof of this task's work/, { selector: 'div' })).toBeTruthy()
    expect(screen.queryByText(/This task wrote this check itself/)).toBeNull()
    // a check the task really wrote keeps its own words
    expect(screen.getByText(/npm test/).textContent).toContain('(its own)')
    // a check that was not run says so — not "could not run"
    const unjudged = screen.getByText(/acceptance: node q\.js/)
    expect(unjudged.textContent).toContain('could not be judged')
    expect(unjudged.textContent).not.toContain('could not run')
  })
})

describe('BlueprintPanel — the not-proof note belongs to a pass', () => {
  it('a failing row with the mark does not say a pass was not counted', () => {
    useSessions.setState({
      sessions: [{ id: 'sess-1', title: 'T', status: 'done', pinned: false, category: '' } as any],
      selectedId: 'sess-1',
    })
    useBlueprint.setState({
      nodes: [{
        ...node('a', 'blocked'),
        check_results: [
          { type: 'command', name: 'project suite', passed: false, output: 'REGRESSION',
            not_the_work: 'it is the suite of api, and this task changed nothing in api' },
        ],
      }],
      sessionId: 'sess-1',
    })
    render(<BlueprintPanel />)
    fireEvent.click(screen.getByText(/project suite/))
    expect(screen.queryByText(/not counted as proof of this task's work/)).toBeNull()
  })
})

describe('Run plan and the decision cards', () => {
  it('reads the cards back from the server instead of clearing them', async () => {
    useSessions.setState({
      sessions: [{ id: 'sess-1', title: 'Test', status: 'blocked', pinned: false, category: '' } as any],
      selectedId: 'sess-1',
    })
    useBlueprint.setState({ nodes: [node('a', 'done'), node('b', 'blocked')], sessionId: 'sess-1' })
    useBlocked.setState({ pending: [{ id: 'bk1', task_id: 'b', title: 'Task b', feedback: 'stuck' }] })
    const spy = vi.spyOn(api, 'runPlan').mockResolvedValue({ ok: true })
    // b was broken down by hand, so the run never takes it back: its question still stands.
    const pending = vi.spyOn(api, 'getPending').mockResolvedValue({
      pending: [{ type: 'blocked_task', id: 'bk1', task_id: 'b', title: 'Task b', feedback: 'stuck' }],
    })

    render(<BlueprintPanel />)
    fireEvent.click(screen.getAllByText('Run plan')[0])

    await waitFor(() => expect(pending).toHaveBeenCalledWith('sess-1'))
    await waitFor(() => expect(useBlocked.getState().pending.map((p) => p.id)).toEqual(['bk1']))
    spy.mockRestore()
    pending.mockRestore()
  })
})

describe('Run plan in another session', () => {
  it('does not write the cards it read onto the session now on screen', async () => {
    useSessions.setState({
      sessions: [
        { id: 'sess-1', title: 'One', status: 'blocked', pinned: false, category: '' } as any,
        { id: 'sess-2', title: 'Two', status: 'blocked', pinned: false, category: '' } as any,
      ],
      selectedId: 'sess-1',
    })
    useBlueprint.setState({ nodes: [node('a', 'blocked')], sessionId: 'sess-1' })
    useBlocked.setState({ pending: [{ id: 'bk-new', task_id: 'a', title: 'Task a', feedback: 'live', session_id: 'sess-2' }] })
    const spy = vi.spyOn(api, 'runPlan').mockResolvedValue({ ok: true })
    const pending = vi.spyOn(api, 'getPending').mockImplementation(async () => {
      useSessions.setState({ selectedId: 'sess-2' })      // the person switched while it was read
      return { pending: [{ type: 'blocked_task', id: 'bk-old', task_id: 'a', title: 'Task a', feedback: 'old' }] }
    })

    render(<BlueprintPanel />)
    fireEvent.click(screen.getAllByText('Run plan')[0])

    await waitFor(() => expect(pending).toHaveBeenCalledWith('sess-1'))
    await waitFor(() => expect(spy).toHaveBeenCalled())
    expect(useBlocked.getState().pending.map((p) => p.id)).toEqual(['bk-new'])
    spy.mockRestore()
    pending.mockRestore()
  })
})

describe('cards from another session', () => {
  it('are not shown on this session\'s tasks', () => {
    useSessions.setState({
      sessions: [{ id: 'sess-1', title: 'One', status: 'blocked', pinned: false, category: '' } as any],
      selectedId: 'sess-1',
    })
    useBlueprint.setState({ nodes: [node('a', 'blocked')], sessionId: 'sess-1' })
    useBlocked.setState({ pending: [{ id: 'bk-other', task_id: 'a', title: 'Task a', feedback: 'from elsewhere', session_id: 'sess-2' }] })

    render(<BlueprintPanel />)

    expect(screen.queryByText('from elsewhere')).toBeNull()
    expect(screen.queryAllByText('Reset').length).toBe(1)     // the task keeps its own way out
  })
})

describe('BlueprintPanel — a task says what it reported', () => {
  it('shows the one-line report under the task', () => {
    useSessions.setState({
      sessions: [{ id: 'sess-1', title: 'T', status: 'done', pinned: false, category: '' } as any],
      selectedId: 'sess-1',
    })
    useBlueprint.setState({
      nodes: [{ ...node('a', 'done'), report_line: 'reported done · approved · checked: ran unittest, 4 passed' }],
      sessionId: 'sess-1',
    } as any)
    const { container } = render(<BlueprintPanel />)
    expect(container.querySelector('[data-report-line]')?.textContent).toBe('reported done · approved · checked: ran unittest, 4 passed')
  })
})

describe('BlueprintPanel — a cancelled task', () => {
  it('reads as cancelled, says why, and can be put back in line', () => {
    useSessions.setState({
      sessions: [{ id: 'sess-1', title: 'T', status: 'done', pinned: false, category: '' } as any],
      selectedId: 'sess-1',
    })
    useBlueprint.setState({
      nodes: [node('a', 'done'), { ...node('b', 'cancelled'), cancel_reason: 'nothing needs it' }],
      sessionId: 'sess-1',
    } as any)
    const { container } = render(<BlueprintPanel />)
    // Two renderers carry data-plan-row: the cockpit's plan rail (it has data-state) and the panel's
    // own list. The rail row gets its cancelled box; the panel row says why and has the Reset.
    const rows = Array.from(container.querySelectorAll('[data-plan-row="b"]')) as HTMLElement[]
    expect(rows.find((r) => r.hasAttribute('data-state'))?.getAttribute('data-state')).toBe('cancelled')
    const row = rows.find((r) => !r.hasAttribute('data-state')) as HTMLElement
    expect(row.textContent).toContain('Cancelled')
    expect(row.querySelector('[data-cancel-reason]')?.textContent).toBe('Cancelled: nothing needs it')
    expect(within(row).getByRole('button', { name: 'Reset' })).toBeTruthy()
  })
})

describe('BlueprintPanel — a task Glyph added while it ran', () => {
  it('says so, so it can be audited', () => {
    useSessions.setState({
      sessions: [{ id: 'sess-1', title: 'T', status: 'done', pinned: false, category: '' } as any],
      selectedId: 'sess-1',
    })
    useBlueprint.setState({
      nodes: [node('a', 'done'), { ...node('b', 'todo'), added_by: 'coordinator' }],
      sessionId: 'sess-1',
    } as any)
    const { container } = render(<BlueprintPanel />)
    expect(container.querySelector('[data-plan-row="b"] [data-added-by]')?.textContent).toBe('added during the run')
    expect(container.querySelector('[data-plan-row="a"] [data-added-by]')).toBeNull()
  })
})

describe('BlueprintPanel — a row with a long wait list', () => {
  it('keeps the title a real width and lets the wait list wrap and truncate', () => {
    // A title on a zero basis (flex-1) beside shrink-0 badges was squeezed to one letter per line.
    useSessions.setState({
      sessions: [{ id: 'sess-1', title: 'T', status: 'running', pinned: false, category: '' } as any],
      selectedId: 'sess-1',
    })
    useBlueprint.setState({
      nodes: [node('a', 'done'), { ...node('b', 'todo'), after: ['05f-visuel-polvering', '06a-auto-render-beslutninger', 'a'] }],
      sessionId: 'sess-1',
    } as any)
    const { container } = render(<BlueprintPanel />)
    const title = container.querySelector('[data-plan-row="b"] [data-plan-title]') as HTMLElement
    expect(title.className).toContain('basis-48')
    expect(title.className).not.toContain('flex-1')
    const after = container.querySelector('[data-plan-row="b"] [data-after]') as HTMLElement
    expect(after.className).toContain('truncate')
    expect(after.className).not.toContain('shrink-0')
    expect(after.getAttribute('title')).toBe('after 05f-visuel-polvering, 06a-auto-render-beslutninger, a')
  })
})
