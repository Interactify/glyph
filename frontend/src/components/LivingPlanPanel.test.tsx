// @vitest-environment jsdom
import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { LivingPlanPanel } from './LivingPlanPanel'
import { api, type LivingPlan } from '../lib/api'
import { useLivingPlan } from '../store/livingPlan'
import { useSessions } from '../store/sessions'
import { useComposer } from '../store/composer'

const SAMPLE_PLAN: LivingPlan = {
  goal: 'Build a 2.5D boxy platformer in Three.js.',
  out_of_scope: ['Multiplayer'],
  approved: false,
  pause_between_milestones: false,
  updated_at: 1000,
  milestones: [
    {
      id: 'm1',
      title: 'Playable boxy runner in one test level',
      verify: 'npm run build && npx vitest run',
      status: 'todo',
      tasks: [
        { id: 'm1-scaffold', title: 'Scaffold Vite + TS + Three.js', status: 'todo', notes: '' },
        { id: 'm1-physics', title: 'Tile-grid collision & movement', status: 'done', notes: 'green' },
      ],
    },
    {
      id: 'm2',
      title: 'Enemies, blocks, and powerups',
      verify: 'All gameplay sim tests green',
      status: 'todo',
      tasks: [],
    },
  ],
}

beforeEach(() => {
  vi.restoreAllMocks()
  useLivingPlan.setState({ bySession: {}, loading: {}, starting: {} })
  useSessions.setState({
    sessions: [{
      id: 's1',
      project_id: 'p1',
      title: 'Mario',
      status: 'idle',
      pinned: 0,
      plan_mode: 0,
    }],
    selectedId: 's1',
  })
  vi.spyOn(api, 'getLivingPlan').mockResolvedValue({ ok: true, plan: null })
})

afterEach(() => cleanup())

describe('LivingPlanPanel', () => {
  it('shows a 1-click Turn on Plan mode button when no plan exists yet', async () => {
    const setPlanMode = vi.spyOn(api, 'setPlanMode').mockResolvedValue(undefined)
    const onSwitch = vi.fn()

    render(<LivingPlanPanel sessionId="s1" onSwitchToChat={onSwitch} />)
    fireEvent.click(screen.getByRole('button', { name: 'Turn on Plan mode' }))

    await waitFor(() => {
      expect(setPlanMode).toHaveBeenCalledWith('s1', true)
      expect(onSwitch).toHaveBeenCalled()
    })
  })

  it('renders milestones, M1 tasks, rolling-wave future hint, task toggle, pause toggle, and Approve & start', async () => {
    vi.spyOn(api, 'getLivingPlan').mockResolvedValue({ ok: true, plan: SAMPLE_PLAN })
    const saveSpy = vi.spyOn(api, 'saveLivingPlan').mockImplementation(async (_sid, patch) => ({
      ok: true,
      plan: { ...SAMPLE_PLAN, ...patch } as LivingPlan,
    }))
    const startSpy = vi.spyOn(api, 'startLivingPlan').mockResolvedValue({
      ok: true,
      plan: { ...SAMPLE_PLAN, approved: true },
    })
    const onSwitch = vi.fn()

    render(<LivingPlanPanel sessionId="s1" onSwitchToChat={onSwitch} />)

    await waitFor(() => expect(screen.getByTestId('living-plan-panel')).toBeTruthy())
    expect(screen.getByTestId('plan-status-badge').textContent).toBe('draft')

    const m1 = screen.getByTestId('milestone-m1')
    expect(within(m1).getByText('Scaffold Vite + TS + Three.js')).toBeTruthy()
    const m2 = screen.getByTestId('milestone-m2')
    expect(m2.textContent).toContain('Tasks will be planned from real code')

    // Toggle task checkbox
    fireEvent.click(screen.getByLabelText('Toggle task Scaffold Vite + TS + Three.js'))
    await waitFor(() => expect(saveSpy).toHaveBeenCalled())

    // Toggle pause between milestones
    fireEvent.click(screen.getByLabelText(/Pause after each milestone/i))
    await waitFor(() => expect(saveSpy).toHaveBeenCalledWith('s1', { pause_between_milestones: true }))

    // Approve & start
    fireEvent.click(screen.getByRole('button', { name: 'Approve & start' }))
    await waitFor(() => {
      expect(startSpy).toHaveBeenCalledWith('s1', expect.any(Object))
      expect(onSwitch).toHaveBeenCalled()
    })
  })

  it('lets the user edit goal and milestone titles inline before starting', async () => {
    vi.spyOn(api, 'getLivingPlan').mockResolvedValue({ ok: true, plan: SAMPLE_PLAN })
    const saveSpy = vi.spyOn(api, 'saveLivingPlan').mockImplementation(async (_sid, patch) => ({
      ok: true,
      plan: { ...SAMPLE_PLAN, ...patch } as LivingPlan,
    }))

    render(<LivingPlanPanel sessionId="s1" />)
    await waitFor(() => expect(screen.getByTestId('living-plan-panel')).toBeTruthy())

    fireEvent.click(screen.getByRole('button', { name: 'Edit' }))
    fireEvent.change(screen.getByLabelText('Plan goal'), { target: { value: 'Updated goal' } })
    fireEvent.click(screen.getByRole('button', { name: 'Save' }))

    await waitFor(() => expect(saveSpy).toHaveBeenCalledWith('s1', expect.objectContaining({ goal: 'Updated goal' })))
  })
})
