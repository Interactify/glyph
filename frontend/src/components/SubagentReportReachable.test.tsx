// @vitest-environment jsdom
/**
 * A sub-agent's REPORT is only readable in one place: the thread behind its line in the
 * conversation. The conversation deliberately does not carry it (it is not the orchestrator
 * speaking), and get_timeline leaves it out of the rehydrated view. So if the drill-in does not
 * show it, nobody can read it at all.
 *
 * These tests drive the row through the order the server actually produces, which is what made the
 * first attempt wrong:
 *   run_leaf  -> emit(DelegationComplete)      <- the client settles the row HERE
 *   verify_leaf (an LLM call, seconds to minutes)
 *   _on_done  -> flush_persist()               <- the thread is written to the DB HERE
 * Asking once "the moment it stops running" therefore always came back empty, and nothing asked
 * again. Originally written as a reviewer's probe that these three cases were broken; kept, and
 * turned around to assert they are not.
 */
import { describe, it, expect, beforeEach, afterEach, vi } from 'vitest'
import { render, screen, act } from '@testing-library/react'
import { useSessionState } from '../store/sessionState'
import { useDelegations } from '../store/delegations'
import { api } from '../lib/api'
import { Bubble } from './ConversationPane'

const noop = { running: false, onEdit: () => {}, onRegenerate: () => {}, onBranch: () => {} }

function Row({ sessionId }: { sessionId: string }) {
  const m = useSessionState((s) => s.slices[sessionId]?.messages.find((x) => x.role === 'subagent'))
  return m ? <Bubble {...noop} m={m as any} sessionId={sessionId} /> : null
}

const THREAD = [
  { kind: 'tool', id: 't1', session_id: 's1', tool: 'files', summary: 'camera_rig.tscn', ok: 1, ms: 12 },
  { kind: 'tool', id: 't2', session_id: 's1', tool: 'shell', summary: 'godot --check', ok: 1, ms: 30 },
  { kind: 'message', id: 'm1', session_id: 's1', role: 'assistant',
    content: 'Scenen er bygget og testet — her er hvad jeg fandt.' },
]

beforeEach(() => {
  useSessionState.setState({ slices: {} })
  useDelegations.setState({ bySession: {}, openEvents: {} })
})
afterEach(() => { vi.restoreAllMocks() })

function feed(ev: any, sid = 's1') {
  useSessionState.getState().handleEvent({ ...ev, session_id: sid })
}

const tick = () => act(async () => { await new Promise((r) => setTimeout(r, 60)) })

describe("a sub-agent's report, after it finishes", () => {
  it('arrives once the server has written it, not only if it was written in time', async () => {
    let persisted = false
    vi.spyOn(api, 'delegationEvents')
      .mockImplementation(async () => (persisted ? (THREAD as any) : []))

    feed({ type: 'delegation_started', id: 'd1', task: 'Byg camera rig' })
    for (const t of ['t1', 't2', 't3']) {
      feed({ type: 'tool_call_start', id: t, tool: 'files', args_raw: '{}', delegation_id: 'd1' })
    }
    render(<Row sessionId="s1" />)
    await act(async () => { screen.getAllByRole('button')[0].click() })   // open it to watch
    expect(screen.getAllByText('files').length).toBe(3)                // live steps meanwhile

    await act(async () => { feed({ type: 'delegation_complete', id: 'd1', ok: true, result: 'x' }) })
    expect(screen.queryByText(/Scenen er bygget/)).toBeNull()          // not flushed yet

    persisted = true                        // verification finished; _on_done -> flush_persist ran
    await act(async () => { await useDelegations.getState().open('d1') })   // the next poll lands
    // A row you opened stays open when its sub-agent finishes, and the report lands in it.
    expect(screen.getByText(/Scenen er bygget og testet/)).toBeTruthy()
  })

  it("the server's thread and the live steps are one list: the report shows, nothing is doubled", async () => {
    // The server's rows used to REPLACE the live ones outright. That kept the report visible, and
    // it also hid every step the server had not written yet — one mid-run screenshot flush, and a
    // working sub-agent's later steps vanished until the next boundary. They are merged on the
    // tool-call id both copies carry instead.
    vi.spyOn(api, 'delegationEvents').mockResolvedValue(THREAD as any)
    feed({ type: 'delegation_started', id: 'd1', task: 'Byg camera rig' })
    feed({ type: 'tool_call_start', id: 't1', tool: 'files', args_raw: '{}', delegation_id: 'd1' })
    feed({ type: 'tool_call_start', id: 't2', tool: 'shell', args_raw: '{}', delegation_id: 'd1' })
    for (const t of ['t3', 't4', 't5']) {   // started, never returned: nothing the server could write
      feed({ type: 'tool_call_start', id: t, tool: 'files', args_raw: '{}', delegation_id: 'd1' })
    }
    feed({ type: 'delegation_complete', id: 'd1', ok: true, result: 'x' })
    render(<Row sessionId="s1" />)
    await act(async () => { screen.getAllByRole('button')[0].click() })
    await act(async () => { await useDelegations.getState().open('d1') })
    expect(screen.getByText(/Scenen er bygget og testet/)).toBeTruthy()
    expect(screen.queryAllByText('shell').length).toBe(1)     // t2 once, not the server's AND the live copy
    expect(screen.queryAllByText('files').length).toBe(4)     // t1 once, and the three that never returned
    // …which say so, rather than reading as done or as still going.
    expect(screen.getAllByTitle('Stopped before it returned').length).toBe(3)
  })
})

describe('a sub-agent left running by a process that is gone', () => {
  it('does not poll once it has been settled', async () => {
    const spy = vi.spyOn(api, 'delegationEvents').mockResolvedValue(THREAD as any)
    // settle_orphan_delegations repairs these on connect — the 29 rows in the real database come
    // back as 'stopped', so the row neither says "working…" nor asks the server again.
    useSessionState.getState().rehydrate('s2', [
      { kind: 'delegation', id: 'd9', title: 'Byg det', status: 'stopped', ms: null,
        at: '2026-06-25 14:20:53' },
    ] as any)
    render(<Row sessionId="s2" />)
    expect(screen.queryByText(/working/)).toBeNull()

    await act(async () => { screen.getAllByRole('button')[0].click() })
    await tick()
    const after = spy.mock.calls.length
    await tick()
    expect(spy.mock.calls.length).toBe(after)     // opened once, then left alone
  })
})

describe('a session reopened mid-run, where the live rows are gone', () => {
  it('still gets the report of a sub-agent that finishes during the visit', async () => {
    // rehydrate leaves a sub-agent's steps out of `activity` on purpose, so there is no live row
    // to fall back on — and the thread is written only at the next flush boundary.
    let persisted = false
    vi.spyOn(api, 'delegationEvents')
      .mockImplementation(async () => (persisted ? (THREAD as any) : []))
    useSessionState.getState().rehydrate('s3', [
      { kind: 'delegation', id: 'd1', title: 'Byg camera rig', status: 'running', task: '',
        at: '2026-09-12 10:00:00' },
    ] as any)
    render(<Row sessionId="s3" />)
    await act(async () => { screen.getAllByRole('button')[0].click() })   // open the running row
    await act(async () => { await Promise.resolve() })        // let the first read come back empty
    expect(screen.getByText(/Nothing was recorded for this one/)).toBeTruthy()
    await act(async () => {
      useSessionState.getState().handleEvent(
        { type: 'delegation_complete', id: 'd1', ok: true, result: 'x', session_id: 's3' } as any)
    })

    persisted = true
    await act(async () => { await useDelegations.getState().open('d1') })
    expect(screen.getByText(/Scenen er bygget og testet/)).toBeTruthy()
  })
})

describe('the polling itself', () => {
  it('does not turn every answer into another question', async () => {
    // Putting the fetched rows in the effect's dependency list makes every answer a new identity,
    // which re-runs the effect, which fetches again — an unbroken loop of requests for as long as
    // the row is open. It cost a real 5-second test timeout before it was anything else.
    const spy = vi.spyOn(api, 'delegationEvents').mockResolvedValue(THREAD as any)
    feed({ type: 'delegation_started', id: 'd1', task: 'Byg' })
    feed({ type: 'delegation_complete', id: 'd1', ok: true, result: 'x' })
    render(<Row sessionId="s1" />)

    await act(async () => { screen.getAllByRole('button')[0].click() })
    await tick(); await tick()

    expect(spy.mock.calls.length).toBeLessThanOrEqual(2)
  })

  it('keeps up while it runs, and lets go once the thread has arrived', async () => {
    vi.useFakeTimers()
    try {
      const spy = vi.spyOn(api, 'delegationEvents').mockResolvedValue([] as any)
      feed({ type: 'delegation_started', id: 'd1', task: 'Byg' })
      render(<Row sessionId="s1" />)
      await act(async () => { screen.getAllByRole('button')[0].click() })

      await act(async () => { await vi.advanceTimersByTimeAsync(16_000) })
      const whileRunning = spy.mock.calls.length
      expect(whileRunning).toBeGreaterThan(1)                 // it is still working: keep asking

      spy.mockResolvedValue(THREAD as any)
      await act(async () => { feed({ type: 'delegation_complete', id: 'd1', ok: true, result: 'x' }) })
      await act(async () => { await vi.advanceTimersByTimeAsync(60_000) })
      const settled = spy.mock.calls.length
      await act(async () => { await vi.advanceTimersByTimeAsync(60_000) })
      expect(spy.mock.calls.length).toBe(settled)             // thread in hand: stop asking
    } finally {
      vi.useRealTimers()
    }
  })

  it('gives up after a couple of minutes if the thread never arrives', async () => {
    vi.useFakeTimers()
    try {
      const spy = vi.spyOn(api, 'delegationEvents').mockResolvedValue([] as any)
      feed({ type: 'delegation_started', id: 'd1', task: 'Byg' })
      feed({ type: 'delegation_complete', id: 'd1', ok: true, result: 'x' })
      render(<Row sessionId="s1" />)
      await act(async () => { screen.getAllByRole('button')[0].click() })

      await act(async () => { await vi.advanceTimersByTimeAsync(10 * 60_000) })
      expect(spy.mock.calls.length).toBeLessThan(30)          // ~2 minutes of asking, then quiet
    } finally {
      vi.useRealTimers()
    }
  })
})

describe("an opened sub-agent says which behaviours spoke in its run", () => {
  it('reads them beside the thread and shows name × count', async () => {
    vi.spyOn(api, 'delegationEvents').mockResolvedValue(THREAD as any)
    const spy = vi.spyOn(api, 'delegationBehaviours').mockResolvedValue([{ name: 'read_loop', count: 1, tokens: 60 }])
    feed({ type: 'delegation_started', id: 'd1', task: 'Byg camera rig' })
    feed({ type: 'delegation_complete', id: 'd1', ok: true, result: 'x' })
    render(<Row sessionId="s1" />)
    expect(spy).not.toHaveBeenCalled()                                   // a folded row reads nothing
    await act(async () => { screen.getAllByRole('button')[0].click() })
    await tick()
    expect(spy).toHaveBeenCalledWith('d1')
    expect(screen.getByTestId('spoke-line').textContent).toBe('spoke: read_loop ×1')
  })

  it('shows what it saw live before the server has written it, without counting it twice', async () => {
    vi.spyOn(api, 'delegationEvents').mockResolvedValue(THREAD as any)
    let written: any[] = []
    vi.spyOn(api, 'delegationBehaviours').mockImplementation(async () => written)
    feed({ type: 'delegation_started', id: 'd1', task: 'Byg camera rig' })
    feed({ type: 'behaviour_spoke', name: 'read_loop', tokens: 60, delegation_id: 'd1' })
    feed({ type: 'behaviour_spoke', name: 'cut_off', tokens: 30, delegation_id: 'd2' })   // another's
    render(<Row sessionId="s1" />)
    await act(async () => { screen.getAllByRole('button')[0].click() })
    await tick()
    // the read came back empty (the flush is scheduled, not done) — the live tally still shows
    expect(screen.getByTestId('spoke-line').textContent).toBe('spoke: read_loop ×1')
    feed({ type: 'behaviour_spoke', name: 'no_progress', tokens: 45, delegation_id: 'd1' })
    await tick()
    expect(screen.getByTestId('spoke-line').textContent).toBe('spoke: read_loop ×1 · no_progress ×1')
    // now written: the same behaviours, read back — merged, not added to what was seen live
    written = [{ name: 'read_loop', count: 1, tokens: 60 }, { name: 'no_progress', count: 1, tokens: 45 }]
    feed({ type: 'delegation_complete', id: 'd1', ok: true, result: 'x' })
    await tick()
    expect(screen.getByTestId('spoke-line').textContent).toBe('spoke: read_loop ×1 · no_progress ×1')
  })
})
