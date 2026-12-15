// @vitest-environment jsdom
import { describe, it, expect, beforeEach } from 'vitest'
import { render, screen } from '@testing-library/react'
import { PlanCockpit } from './PlanCockpit'
import { useSessionState, EMPTY_SLICE } from '../store/sessionState'
import { useBlueprint } from '../store/blueprint'
import type { BlueprintNode } from '../lib/blueprintTree'

// ── Test data ────────────────────────────────────────────────────────────────

const SESSION_ID = 'test-session-1'

const NODES: BlueprintNode[] = [
  {
    id: 'n1',
    title: 'Architecture',
    status: 'done',
    acceptance: '',
    interfaces: '',
    parent: null,
    children: ['n2'],
  },
  {
    id: 'n2',
    title: 'Player on foot',
    status: 'in_progress',
    acceptance: '',
    interfaces: '',
    parent: 'n1',
    children: [],
  },
  {
    id: 'n3',
    title: 'Car physics',
    status: 'todo',
    acceptance: '',
    interfaces: '',
    parent: null,
    children: [],
  },
]

// ── Store reset helpers ───────────────────────────────────────────────────────

beforeEach(() => {
  // Reset session state to empty
  useSessionState.setState({ slices: {} })
  // Reset blueprint nodes
  useBlueprint.setState({ nodes: [], sessionId: null })
})

// ── Tests ────────────────────────────────────────────────────────────────────

describe('PlanCockpit', () => {
  it('renders nothing when not running AND no plan exists', () => {
    // nodes is empty (default), sessionRunning=false
    const { container } = render(
      <PlanCockpit sessionId={SESSION_ID} sessionRunning={false} />,
    )
    expect(container.firstChild).toBeNull()
  })

  it('renders the cockpit when sessionRunning is true (even without a plan)', () => {
    render(<PlanCockpit sessionId={SESSION_ID} sessionRunning={true} />)
    // The task column is the plan rail (redesign A2 Task 3): `PLAN` eyebrow, with live/idle beside it.
    expect(screen.getByText('Plan')).toBeTruthy()
    expect(screen.getByText('live')).toBeTruthy()
    expect(screen.getByText('Live')).toBeTruthy()
  })

  it('renders when not running but a plan (nodes) exists', () => {
    useBlueprint.setState({ nodes: NODES, sessionId: SESSION_ID })
    const { container } = render(
      <PlanCockpit sessionId={SESSION_ID} sessionRunning={false} />,
    )
    // Should NOT be null — cockpit should be visible
    expect(container.firstChild).not.toBeNull()
    expect(screen.getByText('Architecture')).toBeTruthy()
  })

  it('shows "Last run" label and the plan rail as idle when not running but plan exists', () => {
    useBlueprint.setState({ nodes: NODES, sessionId: SESSION_ID })
    render(<PlanCockpit sessionId={SESSION_ID} sessionRunning={false} />)
    expect(screen.getByText('Last run')).toBeTruthy()
    // NODES has two tasks (leaves), neither done: the rail counts them as the Plan tab does
    expect(screen.getByText('Plan · 0/2')).toBeTruthy()
    expect(screen.getByText('idle')).toBeTruthy()
  })

  it('idle with no prior log shows the "No activity yet" hint instead of "Waiting for activity…"', () => {
    useBlueprint.setState({ nodes: NODES, sessionId: SESSION_ID })
    // cockpitLog is empty, not running
    render(<PlanCockpit sessionId={SESSION_ID} sessionRunning={false} />)
    expect(screen.getByText('No activity yet — run the plan to see live progress.')).toBeTruthy()
    expect(screen.queryByText('Waiting for activity…')).toBeNull()
  })

  it('idle keeps showing the last reasoning text (not the "No activity yet" hint)', () => {
    useBlueprint.setState({ nodes: NODES, sessionId: SESSION_ID })
    useSessionState.setState({
      slices: {
        [SESSION_ID]: {
          ...EMPTY_SLICE,
          currentActivity: null,
          cockpitLog: [
            { logId: 1, kind: 'reasoning', text: 'Generated the road grid.' },
          ],
        },
      },
    })
    render(<PlanCockpit sessionId={SESSION_ID} sessionRunning={false} />)
    // The hint should NOT appear because there is prior output to show
    expect(screen.queryByText('No activity yet — run the plan to see live progress.')).toBeNull()
    expect(screen.getByText(/Generated the road grid/)).toBeTruthy()
  })

  it('idle: the current-node PulseDot has pulse=false (no animation style)', () => {
    useBlueprint.setState({ nodes: NODES, sessionId: SESSION_ID })
    useSessionState.setState({
      slices: {
        [SESSION_ID]: {
          ...EMPTY_SLICE,
          currentActivity: {
            phase: 'execute',
            title: 'Player on foot',
            model: 'qwen3-27b',
            node_id: 'n2',
          },
          cockpitLog: [],
        },
      },
    })
    const { container } = render(<PlanCockpit sessionId={SESSION_ID} sessionRunning={false} />)

    // All PulseDots should have data-pulse="false" (no animation)
    const dots = container.querySelectorAll('[data-pulse]')
    expect(dots.length).toBeGreaterThan(0)
    dots.forEach((dot) => {
      expect(dot.getAttribute('data-pulse')).toBe('false')
    })
  })

  it('running: the PulseDot has pulse=true (animation present)', () => {
    useBlueprint.setState({ nodes: NODES, sessionId: SESSION_ID })
    useSessionState.setState({
      slices: {
        [SESSION_ID]: {
          ...EMPTY_SLICE,
          currentActivity: {
            phase: 'execute',
            title: 'Player on foot',
            model: 'qwen3-27b',
            node_id: 'n2',
          },
          cockpitLog: [],
        },
      },
    })
    const { container } = render(<PlanCockpit sessionId={SESSION_ID} sessionRunning={true} />)

    // All PulseDots that appear (current-node dot + headline dot) should have pulse=true
    const dots = container.querySelectorAll('[data-pulse]')
    expect(dots.length).toBeGreaterThan(0)
    dots.forEach((dot) => {
      expect(dot.getAttribute('data-pulse')).toBe('true')
    })
  })

  it('shows the activity headline, phase badge, and model when currentActivity is set', () => {
    // Seed the store with a currentActivity
    useSessionState.setState({
      slices: {
        [SESSION_ID]: {
          ...EMPTY_SLICE,
          currentActivity: {
            phase: 'decompose',
            title: 'Player on foot',
            model: 'qwen3-27b',
            node_id: 'n2',
          },
          cockpitLog: [],
        },
      },
    })

    render(<PlanCockpit sessionId={SESSION_ID} sessionRunning={true} />)

    // Headline text
    expect(screen.getByText('Player on foot')).toBeTruthy()
    // Phase badge
    expect(screen.getByText('breaking down')).toBeTruthy()
    // Sub-headline with model
    expect(screen.getByText(/qwen3-27b/)).toBeTruthy()
  })

  it('shows the current phase in the headline (title + phase label)', () => {
    useSessionState.setState({
      slices: {
        [SESSION_ID]: {
          ...EMPTY_SLICE,
          currentActivity: {
            phase: 'decompose',
            title: 'Player on foot',
            model: 'qwen3-27b',
            node_id: 'n2',
          },
        },
      },
    })

    render(<PlanCockpit sessionId={SESSION_ID} sessionRunning={true} />)

    expect(screen.getByText('Player on foot')).toBeTruthy()
    expect(screen.getAllByText(/breaking down/i).length).toBeGreaterThan(0)
  })

  it('shows the live reasoning text (mirrors the chat draft)', () => {
    useSessionState.setState({
      slices: {
        [SESSION_ID]: {
          ...EMPTY_SLICE,
          reasoningDraft: 'This task needs splitting into movement and collision.',
        },
      },
    })

    render(<PlanCockpit sessionId={SESSION_ID} sessionRunning={true} />)

    expect(screen.getByText(/This task needs splitting/)).toBeTruthy()
  })

  it('renders a done tool chip with ms', () => {
    useSessionState.setState({
      slices: {
        [SESSION_ID]: {
          ...EMPTY_SLICE,
          currentActivity: {
            phase: 'execute',
            title: 'Player on foot',
            model: 'qwen3-27b',
            node_id: 'n2',
          },
          cockpitLog: [
            {
              logId: 1,
              kind: 'tool',
              id: 't1',
              tool: 'task_decompose',
              status: 'done',
              ms: 1234,
              summary: 'Created 3 subtasks',
            },
          ],
        },
      },
    })

    render(<PlanCockpit sessionId={SESSION_ID} sessionRunning={true} />)

    // Tool chip text: "✓ task_decompose · 1234ms"
    expect(screen.getByText(/✓ task_decompose/)).toBeTruthy()
    expect(screen.getByText(/1234ms/)).toBeTruthy()
  })

  it('renders a running (⏳) tool chip', () => {
    useSessionState.setState({
      slices: {
        [SESSION_ID]: {
          ...EMPTY_SLICE,
          currentActivity: {
            phase: 'execute',
            title: 'Player on foot',
            model: 'qwen3-27b',
            node_id: 'n2',
          },
          cockpitLog: [
            { logId: 1, kind: 'tool', id: 't2', tool: 'write_file', status: 'running' },
          ],
        },
      },
    })

    render(<PlanCockpit sessionId={SESSION_ID} sessionRunning={true} />)

    expect(screen.getByText(/⏳ write_file/)).toBeTruthy()
  })

  it('renders the task tree with done and current nodes', () => {
    useBlueprint.setState({ nodes: NODES, sessionId: SESSION_ID })
    useSessionState.setState({
      slices: {
        [SESSION_ID]: {
          ...EMPTY_SLICE,
          currentActivity: {
            phase: 'execute',
            title: 'Player on foot',
            model: 'qwen3-27b',
            node_id: 'n2',
          },
          cockpitLog: [],
        },
      },
    })

    render(<PlanCockpit sessionId={SESSION_ID} sessionRunning={true} />)

    // All node titles visible
    expect(screen.getAllByText('Architecture').length).toBeGreaterThan(0)
    expect(screen.getAllByText('Player on foot').length).toBeGreaterThan(0)
    expect(screen.getByText('Car physics')).toBeTruthy()
  })

  it('shows "Possible loop — N/limit" chip when loopProgress.count > 0', () => {
    useBlueprint.setState({ nodes: NODES, sessionId: SESSION_ID })
    useSessionState.setState({
      slices: {
        [SESSION_ID]: {
          ...EMPTY_SLICE,
          loopProgress: { count: 3, limit: 5 },
        },
      },
    })
    render(<PlanCockpit sessionId={SESSION_ID} sessionRunning={true} />)
    expect(screen.getByText(/Possible loop — 3\/5/)).toBeTruthy()
    const chip = screen.getByTestId('loop-chip')
    // warning colours (not danger)
    expect((chip as HTMLElement).style.color).toBe('var(--warning)')
  })

  it('shows "Stopped (loop)" chip at limit', () => {
    useBlueprint.setState({ nodes: NODES, sessionId: SESSION_ID })
    useSessionState.setState({
      slices: {
        [SESSION_ID]: {
          ...EMPTY_SLICE,
          loopProgress: { count: 5, limit: 5 },
        },
      },
    })
    render(<PlanCockpit sessionId={SESSION_ID} sessionRunning={false} />)
    expect(screen.getByText(/Stopped \(loop\)/)).toBeTruthy()
    const chip = screen.getByTestId('loop-chip')
    expect((chip as HTMLElement).style.color).toBe('var(--danger)')
  })

  it('shows no loop chip when loopProgress is null', () => {
    useBlueprint.setState({ nodes: NODES, sessionId: SESSION_ID })
    render(<PlanCockpit sessionId={SESSION_ID} sessionRunning={true} />)
    expect(screen.queryByTestId('loop-chip')).toBeNull()
  })

  it('highlights the current node (node_id match) in the task tree', () => {
    useBlueprint.setState({ nodes: NODES, sessionId: SESSION_ID })
    useSessionState.setState({
      slices: {
        [SESSION_ID]: {
          ...EMPTY_SLICE,
          currentActivity: {
            phase: 'execute',
            title: 'Player on foot',
            model: 'qwen3-27b',
            node_id: 'n2',
          },
          cockpitLog: [],
        },
      },
    })

    const { container } = render(<PlanCockpit sessionId={SESSION_ID} sessionRunning={true} />)

    // The "Player on foot" row is the running one: framed, led by the accent's blinking box
    const currentRow = container.querySelector('[data-plan-row="n2"]') as HTMLElement
    expect(currentRow.textContent).toContain('Player on foot')
    expect(currentRow.getAttribute('data-state')).toBe('running')
    expect(currentRow.className).toContain('border-[var(--border-soft)]')
    expect(currentRow.querySelector('[data-plan-box]')!.className).toContain('text-[var(--accent)]')
  })

  it('renders the IDE cockpit (file tree) when files exist', async () => {
    useSessionState.setState({
      slices: {
        [SESSION_ID]: {
          ...EMPTY_SLICE,
          files: [{ path: 'src/world.js', folder: 'src', name: 'world.js', content: 'x',
                    bytes: 1, status: 'writing', at: 0 }],
        },
      },
    })
    render(<PlanCockpit sessionId={SESSION_ID} sessionRunning={true} />)
    // IdeCockpit is its own chunk (A3 Task 2): it arrives through a lazy boundary.
    expect(await screen.findByText('world.js')).toBeTruthy()
  })

  it('falls back to the LiveConsole (no file rows) when there are no files', () => {
    // A plain running session with no files → old behaviour, "Live" label present.
    render(<PlanCockpit sessionId={SESSION_ID} sessionRunning={true} />)
    expect(screen.getByText('Live')).toBeTruthy()
    expect(screen.queryByText('world.js')).toBeNull()
  })

  it('a wave: the headline says how many other tasks run at once, their titles as its tooltip', () => {
    useSessionState.setState({
      slices: {
        [SESSION_ID]: {
          ...EMPTY_SLICE,
          currentActivity: {
            phase: 'execute', title: 'Player on foot', model: 'm', node_id: 'n2',
            running: ['Car physics', 'Traffic'],
          },
          cockpitLog: [],
        },
      },
    })
    render(<PlanCockpit sessionId={SESSION_ID} sessionRunning={true} />)
    const chip = screen.getByText('+2 at once')
    expect(chip.closest('[title]')?.getAttribute('title')).toBe('Car physics, Traffic')
  })

  it('a leaf running alone renders no count', () => {
    useSessionState.setState({
      slices: {
        [SESSION_ID]: {
          ...EMPTY_SLICE,
          currentActivity: { phase: 'execute', title: 'Player on foot', model: 'm', node_id: 'n2' },
          cockpitLog: [],
        },
      },
    })
    render(<PlanCockpit sessionId={SESSION_ID} sessionRunning={true} />)
    expect(screen.queryByText(/at once/)).toBeNull()
  })
})
