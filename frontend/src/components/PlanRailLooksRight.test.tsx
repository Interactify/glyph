// @vitest-environment jsdom
import { describe, it, expect, beforeEach, vi } from 'vitest'
import { render, screen, fireEvent } from '@testing-library/react'
import { PlanCockpit } from './PlanCockpit'
import { BlueprintPanel } from './BlueprintPanel'
import { PlanCard } from './PlanCard'
import { useSessionState, EMPTY_SLICE } from '../store/sessionState'
import { useBlueprint } from '../store/blueprint'
import { useSessions } from '../store/sessions'
import { useScope } from '../store/scope'
import { useBlocked } from '../store/blocked'
import { useQueue } from '../store/queue'
import { useComponents } from '../store/components'
import type { BlueprintNode } from '../lib/blueprintTree'

// Redesign A2 Task 3 — the plan rail of the Terminal Night artboard: `PLAN · d/n`, a progress bar that
// fills by transform, and the tasks as rows led by square pixel boxes. d/n is lib/planProgress's count
// (the tasks — the leaves — not the containers), the same one the Plan tab and the Run step show.

const SID = 's1'
const n = (id: string, status: string, children: string[] = [], parent: string | null = null): BlueprintNode =>
  ({ id, title: `Task ${id}`, status, acceptance: '', interfaces: '', parent, children })

// One milestone over two tasks (one done, one running) and a task still to do: 1 of 3 tasks done.
const TREE: BlueprintNode[] = [
  n('m', 'in_progress', ['a', 'b']),
  n('a', 'done', [], 'm'),
  n('b', 'in_progress', [], 'm'),
  n('c', 'todo'),
]

beforeEach(() => {
  vi.stubGlobal('fetch', vi.fn(async () => ({ json: async () => ({}) })) as any)
  useSessionState.setState({ slices: {} } as any)
  useBlueprint.setState({ nodes: [], plan: {}, sessionId: null } as any)
  useSessions.setState({ sessions: [], selectedId: SID })
  useScope.setState({ dimensions: [], sessionId: null } as any)
  useBlocked.setState({ pending: [] } as any)
  useQueue.setState({ items: [], pauseAfterTask: [] } as any)
  useComponents.setState({ components: [] } as any)
})

const rail = () => document.querySelector('[data-plan-rail]') as HTMLElement
/** The run's activity is on task `id` — what makes its box blink (lib/status planBoxState). */
const onTask = (id: string) => useSessionState.setState({ slices: { [SID]: { ...EMPTY_SLICE,
  currentActivity: { phase: 'execute', title: `Task ${id}`, model: 'm', node_id: id } } } } as any)
const railRow = (id: string) => rail().querySelector(`[data-plan-row="${id}"]`) as HTMLElement
const box = (el: HTMLElement) => el.querySelector('[data-plan-box]') as HTMLElement

describe('the plan rail (the cockpit\'s task column)', () => {
  it('heads itself PLAN · d/n as an eyebrow, counting the tasks, not the milestone', () => {
    useBlueprint.setState({ nodes: TREE, sessionId: SID } as any)
    render(<PlanCockpit sessionId={SID} sessionRunning={true} />)
    const head = screen.getByText('Plan · 1/3')
    expect(head.closest('.eyebrow')).not.toBeNull()
  })

  it('fills its progress bar by transform, from the same count', () => {
    useBlueprint.setState({ nodes: TREE, sessionId: SID } as any)
    render(<PlanCockpit sessionId={SID} sessionRunning={true} />)
    const bar = rail().querySelector('[role="progressbar"]') as HTMLElement
    expect(bar.getAttribute('aria-valuenow')).toBe('1')
    expect(bar.getAttribute('aria-valuemax')).toBe('3')
    const fill = bar.querySelector('.g-fill') as HTMLElement
    expect(Number(fill.style.getPropertyValue('--g-fill'))).toBeCloseTo(1 / 3, 3)
    // no width animation: the fill is scaled, never sized
    expect(fill.style.width).toBe('')
  })

  it('leads each task with a pixel box: ■ done in success, blinking ■ running in the accent, □ todo faint', () => {
    useBlueprint.setState({ nodes: TREE, sessionId: SID } as any)
    onTask('b')
    render(<PlanCockpit sessionId={SID} sessionRunning={true} />)
    expect(box(railRow('a')).textContent).toBe('■')
    expect(box(railRow('a')).className).toContain('text-[var(--success)]')
    expect(box(railRow('a')).getAttribute('aria-label')).toBe('done')

    expect(box(railRow('b')).textContent).toBe('■')
    expect(box(railRow('b')).className).toContain('text-[var(--accent)]')
    expect(box(railRow('b')).className).toContain('g-blink')
    expect(box(railRow('b')).getAttribute('aria-label')).toBe('running')

    expect(box(railRow('c')).textContent).toBe('□')
    expect(box(railRow('c')).className).toContain('text-[var(--faint)]')
    expect(box(railRow('c')).getAttribute('aria-label')).toBe('to do')
  })

  it('frames the running row, and only the running row', () => {
    useBlueprint.setState({ nodes: TREE, sessionId: SID } as any)
    render(<PlanCockpit sessionId={SID} sessionRunning={true} />)
    expect(railRow('b').className).toContain('border-[var(--border-soft)]')
    expect(railRow('a').className).not.toContain('border-[var(--border-soft)]')
    expect(railRow('c').className).not.toContain('border-[var(--border-soft)]')
    expect(railRow('b').className).toContain('g-row')
  })

  it('marks the task the run is on as running, from the activity, even before its status says so', () => {
    useBlueprint.setState({ nodes: [n('x', 'todo'), n('y', 'todo')], sessionId: SID } as any)
    useSessionState.setState({ slices: { [SID]: { ...EMPTY_SLICE,
      currentActivity: { phase: 'execute', title: 'Task y', model: 'm', node_id: 'y' } } } } as any)
    render(<PlanCockpit sessionId={SID} sessionRunning={true} />)
    expect(box(railRow('y')).getAttribute('aria-label')).toBe('running')
    expect(box(railRow('x')).getAttribute('aria-label')).toBe('to do')
  })

  it('does not blink a task nothing is running: a stale in-progress task reads in progress, still', () => {
    useBlueprint.setState({ nodes: TREE, sessionId: SID } as any)
    render(<PlanCockpit sessionId={SID} sessionRunning={false} />)
    expect(box(railRow('b')).className).not.toContain('g-blink')
    expect(box(railRow('b')).getAttribute('aria-label')).toBe('in progress')
  })

  // Final review M8: after a Stop the tree keeps a task in_progress until it is re-run; a later plain
  // chat turn is "a run going" too. Only the task the run's activity names blinks.
  it('does not blink an in-progress task the run is not on, even while the session runs', () => {
    useBlueprint.setState({ nodes: TREE, sessionId: SID } as any)
    render(<PlanCockpit sessionId={SID} sessionRunning={true} />)
    expect(box(railRow('b')).className).not.toContain('g-blink')
    expect(box(railRow('b')).getAttribute('aria-label')).toBe('in progress')
  })

  it('says a blocked task is blocked, not to do', () => {
    useBlueprint.setState({ nodes: [n('x', 'blocked')], sessionId: SID } as any)
    render(<PlanCockpit sessionId={SID} sessionRunning={false} />)
    expect(box(railRow('x')).getAttribute('aria-label')).toBe('blocked')
    expect(box(railRow('x')).className).toContain('text-[var(--danger)]')
  })

  it('heads a run with no plan yet as PLAN, with no count', () => {
    render(<PlanCockpit sessionId={SID} sessionRunning={true} />)
    expect(screen.getByText('Plan').closest('.eyebrow')).not.toBeNull()
    expect(rail().querySelector('[role="progressbar"]')).toBeNull()
  })

  it('moves only through g-* classes: no inline animation left in the cockpit', () => {
    useBlueprint.setState({ nodes: TREE, sessionId: SID } as any)
    useSessionState.setState({ slices: { [SID]: { ...EMPTY_SLICE,
      currentActivity: { phase: 'execute', title: 'Task b', model: 'm', node_id: 'b' },
      reasoningDraft: 'thinking' } } } as any)
    const { container } = render(<PlanCockpit sessionId={SID} sessionRunning={true} />)
    for (const el of Array.from(container.querySelectorAll<HTMLElement>('[style]'))) {
      expect(el.style.animation, el.outerHTML.slice(0, 80)).toBe('')
    }
    expect(container.querySelector('.animate-pulse')).toBeNull()
    // the pulsing dots pulse by class
    expect(container.querySelector('[data-pulse="true"]')!.className).toContain('g-pulse')
  })
})

describe('the Plan tab\'s task list', () => {
  it('leads each task with its pixel box and frames the running one', () => {
    useSessions.setState({ sessions: [{ id: SID, title: 'T', status: 'running', pinned: 0 } as any], selectedId: SID })
    useBlueprint.setState({ nodes: TREE, sessionId: SID } as any)
    onTask('b')
    render(<BlueprintPanel />)
    const list = document.querySelector('[data-plan-list]') as HTMLElement
    const row = (id: string) => list.querySelector(`[data-plan-row="${id}"]`) as HTMLElement
    expect(box(row('a')).textContent).toBe('■')
    expect(box(row('b')).className).toContain('g-blink')
    expect(box(row('c')).textContent).toBe('□')
    expect(row('b').className).toContain('border-[var(--border-soft)]')
    expect(row('a').className).not.toContain('border-[var(--border-soft)]')
    // the running task no longer pulses an hourglass
    expect(list.querySelector('.animate-pulse')).toBeNull()
  })

  it('heads the tab in the eyebrow voice', () => {
    useBlueprint.setState({ nodes: TREE, sessionId: SID } as any)
    render(<BlueprintPanel />)
    expect(screen.getByText(/task tree for the active session/i).closest('.eyebrow')).not.toBeNull()
  })
})

describe('the checklist card in the conversation', () => {
  const withSteps = (plan: { text: string; status: string }[]) =>
    useSessionState.setState({ slices: { [SID]: { ...EMPTY_SLICE, plan } } } as any)

  it('is a bordered card on --panel with no shadow', () => {
    withSteps([{ text: 'one', status: 'done' }, { text: 'two', status: 'active' }])
    const { container } = render(<PlanCard sessionId={SID} />)
    const card = container.firstElementChild as HTMLElement
    expect(card.className).toContain('border')
    expect(card.className).toContain('bg-[var(--panel)]')
    expect(card.className).not.toMatch(/shadow/)
  })

  it('leads each step with a pixel box when opened', () => {
    withSteps([{ text: 'one', status: 'done' }, { text: 'two', status: 'active' }, { text: 'three', status: 'pending' }])
    render(<PlanCard sessionId={SID} />)
    fireEvent.click(screen.getByRole('button'))
    const boxes = Array.from(document.querySelectorAll<HTMLElement>('[data-plan-box]'))
    expect(boxes.map((b) => b.textContent)).toEqual(['■', '■', '□'])
    expect(boxes[0].className).toContain('text-[var(--success)]')
    expect(boxes[1].className).toContain('text-[var(--accent)]')
    expect(boxes[2].className).toContain('text-[var(--faint)]')
  })
})

describe('a checklist step the run ended under', () => {
  // Final review M7: it neither finished nor is still to do, so it is not the □ "to do" box.
  it('reads ■ stopped, in faint', () => {
    useSessionState.setState({ slices: { [SID]: { ...EMPTY_SLICE,
      plan: [{ text: 'one', status: 'done' }, { text: 'two', status: 'stopped' }, { text: 'three', status: 'pending' }] } } } as any)
    render(<PlanCard sessionId={SID} />)
    fireEvent.click(screen.getByRole('button'))
    const boxes = Array.from(document.querySelectorAll<HTMLElement>('[data-plan-box]'))
    expect(boxes.map((b) => [b.textContent, b.getAttribute('aria-label')])).toEqual([['■', 'done'], ['■', 'stopped'], ['□', 'to do']])
    expect(boxes[1].className).toContain('text-[var(--faint)]')
    expect(boxes[1].className).not.toContain('g-blink')
  })
})

describe('the session tabs', () => {
  it("name the Plan tab with the rail's own count, square and pressable", async () => {
    const { SessionTabs } = await import('./SessionTabs')
    const { useSessions } = await import('../store/sessions')
    const { useLivingPlan } = await import('../store/livingPlan')
    useSessions.setState({ selectedId: SID })
    useLivingPlan.setState({
      bySession: {
        [SID]: {
          goal: 'Ship v1',
          out_of_scope: [],
          approved: true,
          pause_between_milestones: false,
          updated_at: 0,
          milestones: [{
            id: 'm1',
            title: 'Milestone 1',
            verify: 'tests pass',
            status: 'in_progress',
            tasks: [
              { id: 't1', title: 'Done task', status: 'done', notes: '' },
              { id: 't2', title: 'Active task', status: 'in_progress', notes: '' },
              { id: 't3', title: 'Next task', status: 'todo', notes: '' },
            ],
          }],
        },
      },
    })
    render(<SessionTabs active="chat" onSelect={() => {}} />)
    const tab = screen.getByRole('button', { name: /Plan · 1\/3/ })
    expect(tab.className).toContain('g-press')
    expect(tab.className).not.toMatch(/rounded/)
  })
})
