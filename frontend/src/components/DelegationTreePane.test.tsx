import { describe, it, expect, vi, beforeEach } from 'vitest'
import { render, screen, fireEvent } from '@testing-library/react'
import { api } from '../lib/api'
import { useDelegations } from '../store/delegations'
import { DelegationTreePane } from './DelegationTreePane'

beforeEach(() => useDelegations.setState({ bySession: {}, openEvents: {} }))

describe('DelegationTreePane (inline)', () => {
  it('renders nothing when the session has no delegations', async () => {
    vi.spyOn(api, 'listDelegations').mockResolvedValue([])
    const { container } = render(<DelegationTreePane sessionId="s1" />)
    // effect runs load() → still empty → stays null
    await Promise.resolve()
    expect(container.firstChild).toBeNull()
  })

  it('lists spawned sub-agents with a count', async () => {
    vi.spyOn(api, 'listDelegations').mockResolvedValue([
      { id: 'd1', session_id: 's1', employee_id: null, parent_delegation_id: null, task: 'byg hero', status: 'done', result: 'ok' },
    ] as any)
    render(<DelegationTreePane sessionId="s1" />)
    expect(await screen.findByText('Sub-agents (1)')).toBeTruthy()
    expect(await screen.findByText('byg hero')).toBeTruthy()
  })

  it('renders nothing when sessionId is null', () => {
    const { container } = render(<DelegationTreePane sessionId={null} />)
    expect(container.firstChild).toBeNull()
  })
})

describe('the rail reads the same thread the conversation row does', () => {
  it("shows the sub-agent's report, not an empty wrench", async () => {
    // /delegations/{id}/events stopped returning only tool events: it now merges the sub-agent's
    // steps AND what it said. This pane printed `ev.tool` for every row, so each report rendered
    // as a bare wrench with nothing after it.
    vi.spyOn(api, 'listDelegations').mockResolvedValue([
      { id: 'd1', session_id: 's1', employee_id: null, parent_delegation_id: null,
        task: 'Byg camera rig', status: 'done', result: '' },
    ] as any)
    vi.spyOn(api, 'delegationEvents').mockResolvedValue([
      { kind: 'tool', tool: 'write_file', summary: 'camera_rig.tscn' },
      { kind: 'message', role: 'assistant', content: 'Scenen er oprettet og testet.' },
    ] as any)

    render(<DelegationTreePane sessionId="s1" />)
    fireEvent.click(await screen.findByText('Byg camera rig'))

    expect(await screen.findByText(/Scenen er oprettet og testet\./)).toBeTruthy()
    expect(screen.getByText(/write_file/)).toBeTruthy()
  })
})

describe('what the rail calls a sub-agent', () => {
  it('uses its title, not the prompt it was handed', async () => {
    vi.spyOn(api, 'listDelegations').mockResolvedValue([
      { id: 'd1', session_id: 's1', employee_id: null, parent_delegation_id: null,
        title: '01a — Project scaffold', status: 'done', result: '',
        task: 'Components around this task (one level):\n  - core …' },
    ] as any)
    render(<DelegationTreePane sessionId="s1" />)
    expect(await screen.findByText('01a — Project scaffold')).toBeTruthy()
    expect(screen.queryByText(/Components around this task/)).toBeNull()
  })

  it('does not tick a sub-agent that was stopped', async () => {
    vi.spyOn(api, 'listDelegations').mockResolvedValue([
      { id: 'd1', session_id: 's1', employee_id: null, parent_delegation_id: null,
        title: 'Stoppet', status: 'stopped', result: '⏹ Stopped by user.', task: '' },
    ] as any)
    render(<DelegationTreePane sessionId="s1" />)
    await screen.findByText('Stoppet')
    expect(screen.queryByText('✓')).toBeNull()
  })
})

describe("a sub-agent's spoken behaviours", () => {
  const one = [{ id: 'd1', session_id: 's1', employee_id: null, parent_delegation_id: null,
                 task: 'Byg menu', status: 'done', result: '' }]

  it('says which behaviours spoke beside its thread, not in it', async () => {
    vi.spyOn(api, 'listDelegations').mockResolvedValue(one as any)
    vi.spyOn(api, 'delegationEvents').mockResolvedValue([
      { kind: 'message', role: 'assistant', content: 'Menuen virker.' }] as any)
    const spy = vi.spyOn(api, 'delegationBehaviours').mockResolvedValue([
      { name: 'read_loop', count: 1, tokens: 60 }, { name: 'cut_off', count: 2, tokens: 50 }])
    render(<DelegationTreePane sessionId="s1" />)
    fireEvent.click(await screen.findByText('Byg menu'))
    expect((await screen.findByTestId('spoke-line')).textContent).toBe('spoke: read_loop ×1 · cut_off ×2')
    expect(spy).toHaveBeenCalledWith('d1')
  })

  it('shows no line when nothing spoke', async () => {
    vi.spyOn(api, 'listDelegations').mockResolvedValue(one as any)
    vi.spyOn(api, 'delegationEvents').mockResolvedValue([
      { kind: 'message', role: 'assistant', content: 'Menuen virker.' }] as any)
    vi.spyOn(api, 'delegationBehaviours').mockResolvedValue([])
    render(<DelegationTreePane sessionId="s1" />)
    fireEvent.click(await screen.findByText('Byg menu'))
    await screen.findByText('Menuen virker.')
    expect(screen.queryByTestId('spoke-line')).toBeNull()
  })
})
