// @vitest-environment jsdom
/**
 * What a sub-agent's line is allowed to SAY about the work behind it.
 *
 * The row is now the only way into a sub-agent's steps and its report, so the sentence it prints
 * when it has nothing to show is load-bearing: "Nothing was recorded for this one." is a statement
 * about the user's work, not a placeholder. These tests drive the two cases where it is false.
 *
 * Measured against the real database (a copy of ~/.glyph/glyph.db, server booted on a free port):
 *   - 8 delegations in sessions that still exist have NO tool_events and NO messages of their own,
 *     but do carry a report in `delegation.result` — e.g. cb860840d33244b58deb3962ae08dc6a,
 *     "Alle 77 tests bestået. Her er et overblik over det, der er leveret: …" (638 chars).
 *     Opening that row in the running app prints "Nothing was recorded for this one."
 *   - Opening ANY row prints that same sentence before the first answer comes back (measured at
 *     5 ms after the click, thread rendered at ~400 ms), because `events` is never undefined:
 *     the live-activity fallback always returns an array, so the "Opening…" branch is unreachable.
 *     When the request fails outright, the sentence is all the user ever gets.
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

const NOTHING = /Nothing was recorded for this one/

beforeEach(() => {
  useSessionState.setState({ slices: {} })
  useDelegations.setState({ bySession: {}, openEvents: {} })
})
// useRealTimers too: a file that leaves fake timers on takes out every OTHER file sharing the
// worker — 11 failures in an unrelated store, green when that file ran alone.
afterEach(() => { vi.useRealTimers(); vi.restoreAllMocks() })

describe('a sub-agent whose only record is its report', () => {
  it('does not say nothing was recorded — the report is right there on the row', async () => {
    // The shape of the 8 real rows: a delegation with a result, no steps, no messages.
    vi.spyOn(api, 'delegationEvents').mockResolvedValue([] as any)
    useSessionState.getState().rehydrate('s1', [
      { kind: 'delegation', id: 'd1', title: 'Strategies module', status: 'done',
        result: 'Alle 77 tests bestået. Her er et overblik over det, der er leveret.',
        at: '2026-06-19 11:00:00' },
    ] as any)
    render(<Row sessionId="s1" />)
    await act(async () => { screen.getByRole('button').click() })
    await act(async () => { await Promise.resolve() })

    expect(screen.queryByText(NOTHING)).toBeNull()
    expect(screen.getByText(/Alle 77 tests bestået/)).toBeTruthy()
  })
})

describe('a thread read while it is still being written', () => {
  it('keeps asking until the report is there, not until the first row is', async () => {
    // flush_persist writes the run's events one INSERT at a time, each with its own commit
    // (db.py add_tool_event:1055, add_message:922), so a poll can land between a sub-agent's first
    // step and its report. The poll stops on "any rows at all" — so that poll is the last one, and
    // the report, whose only reader is this panel, is never asked for again.
    const TOOLS = [
      { kind: 'tool', id: 't1', session_id: 's4', tool: 'files', summary: 'strategies.py', ok: 1 },
      { kind: 'tool', id: 't2', session_id: 's4', tool: 'shell', summary: 'pytest', ok: 1 },
    ]
    const REPORT = { kind: 'message', id: 'm1', session_id: 's4', role: 'assistant',
                     content: 'Alle 77 tests bestået — her er hvad der er leveret.' }
    let thread: any[] = []
    vi.spyOn(api, 'delegationEvents').mockImplementation(async () => thread as any)
    vi.useFakeTimers()
    try {
      useSessionState.getState().handleEvent(
        { type: 'delegation_started', session_id: 's4', id: 'd4', task: 'Strategies module' } as any)
      render(<Row sessionId="s4" />)      // running, so it is already open
      await act(async () => {
        useSessionState.getState().handleEvent(
          { type: 'delegation_complete', session_id: 's4', id: 'd4', ok: true, result: 'x' } as any)
      })

      thread = [...TOOLS]                                   // mid-flush: steps in, report not yet
      await act(async () => { await vi.advanceTimersByTimeAsync(6_000) })
      thread = [...TOOLS, REPORT]                           // flush finishes a moment later
      await act(async () => { await vi.advanceTimersByTimeAsync(120_000) })

      // It closed itself when it finished; reopening must show the report the polling secured.
      await act(async () => { screen.getAllByRole('button')[0].click() })
      expect(screen.getByText(/Alle 77 tests bestået/)).toBeTruthy()
    } finally {
      vi.useRealTimers()
    }
  })
})

describe('a thread that could not be read', () => {
  it('does not report the failure as an empty sub-agent', async () => {
    // A dropped connection, a 500, an expired session cookie: api.delegationEvents rejects and
    // nothing catches it. The row must not turn that into a claim about what the sub-agent did.
    vi.spyOn(api, 'delegationEvents').mockRejectedValue(new TypeError('Failed to fetch'))
    useSessionState.getState().rehydrate('s2', [
      { kind: 'delegation', id: 'd2', title: 'Backtester module', status: 'done',
        at: '2026-06-19 11:00:00' },
    ] as any)
    render(<Row sessionId="s2" />)
    await act(async () => { screen.getByRole('button').click() })
    await act(async () => { await new Promise((r) => setTimeout(r, 20)) })

    expect(screen.queryByText(NOTHING)).toBeNull()
  })

  it('does not claim it before the first answer has even come back', async () => {
    // The row is opened; the request is in flight. "Opening…" exists for exactly this moment and
    // can never render, because the live fallback hands back [] instead of undefined.
    let release: (v: unknown) => void = () => {}
    vi.spyOn(api, 'delegationEvents').mockReturnValue(
      new Promise((res) => { release = res }) as any)
    useSessionState.getState().rehydrate('s3', [
      { kind: 'delegation', id: 'd3', title: 'Ranker module', status: 'done',
        at: '2026-06-19 11:00:00' },
    ] as any)
    render(<Row sessionId="s3" />)
    await act(async () => { screen.getByRole('button').click() })

    expect(screen.queryByText(NOTHING)).toBeNull()   // still asking — say so, or say nothing
    await act(async () => { release([]); await Promise.resolve() })
  })
})

describe('what the row says while it does not yet know', () => {
  it('says it is opening, not that nothing was recorded', async () => {
    let resolve: (v: any) => void = () => {}
    vi.spyOn(api, 'delegationEvents').mockImplementation(() => new Promise((r) => { resolve = r }))
    useSessionState.getState().rehydrate('s9', [
      { kind: 'delegation', id: 'd1', title: 'Byg', status: 'done', ms: 1000,
        at: '2026-09-12 10:00:00' },
    ] as any)
    render(<Row sessionId="s9" />)
    await act(async () => { screen.getByRole('button').click() })

    expect(screen.queryByText(NOTHING)).toBeNull()
    expect(screen.getByText(/Opening/)).toBeTruthy()

    await act(async () => { resolve([]); await Promise.resolve() })
    expect(screen.getByText(NOTHING)).toBeTruthy()     // now it really does know
  })

  it('says the read failed, rather than blaming the sub-agent for it', async () => {
    vi.spyOn(api, 'delegationEvents').mockRejectedValue(new Error('connection dropped'))
    useSessionState.getState().rehydrate('s10', [
      { kind: 'delegation', id: 'd1', title: 'Byg', status: 'done', ms: 1000,
        at: '2026-09-12 10:00:00' },
    ] as any)
    render(<Row sessionId="s10" />)
    await act(async () => { screen.getByRole('button').click() })
    await act(async () => { await Promise.resolve(); await Promise.resolve() })

    expect(screen.queryByText(NOTHING)).toBeNull()
    expect(screen.getByText(/could not be read|kunne ikke/i)).toBeTruthy()
  })
})
