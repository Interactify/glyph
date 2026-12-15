import { describe, it, expect, beforeEach, vi, afterEach } from 'vitest'
import { useSessionState } from './sessionState'

// The context meter is ONE reading: how full the main run's window is. With sub-agents running at
// once (feat/parallel), each of them reports its own window too — tagged with its delegation_id —
// and a meter that took the latest reading from anyone flickered between four different windows.

const SID = 'meter-s1'
const feed = (ev: Record<string, unknown>) =>
  useSessionState.getState().handleEvent({ ...ev, session_id: SID } as any)
const slice = () => useSessionState.getState().get(SID)

beforeEach(() => useSessionState.setState({ slices: {} }))
afterEach(() => vi.useRealTimers())

describe('the context meter reads the main run only', () => {
  it('takes the main run\'s context_usage', () => {
    feed({ type: 'context_usage', used: 1200, limit: 32000, label: 'phase 1', bill: [{ name: 'persona', tokens: 5 }] })
    expect(slice().used).toBe(1200)
    expect(slice().limit).toBe(32000)
    expect(slice().contextLabel).toBe('phase 1')
    expect(slice().bill).toEqual([{ name: 'persona', tokens: 5 }])
  })

  it('ignores a sub-agent\'s context_usage entirely — number, window, label and bill', () => {
    feed({ type: 'context_usage', used: 1200, limit: 32000, bill: [{ name: 'persona', tokens: 5 }] })
    feed({ type: 'context_usage', used: 90000, limit: 131072, label: 'sub', bill: [{ name: 'history', tokens: 9 }],
           delegation_id: 'd1' })
    expect(slice().used).toBe(1200)
    expect(slice().limit).toBe(32000)
    expect(slice().contextLabel).toBe('')
    expect(slice().bill).toEqual([{ name: 'persona', tokens: 5 }])
  })

  it('a sub-agent\'s token_usage never moves the context meter', () => {
    feed({ type: 'context_usage', used: 1200, limit: 32000 })
    feed({ type: 'token_usage', prompt: 70000, completion: 300, delegation_id: 'd1' })
    expect(slice().used).toBe(1200)
    expect(slice().limit).toBe(32000)
  })

  it('still counts a sub-agent\'s tokens as this session\'s spend — tokens are added, not a reading', () => {
    feed({ type: 'token_usage', prompt: 100, completion: 10 })
    feed({ type: 'token_usage', prompt: 50, completion: 5, delegation_id: 'd1' })
    expect(slice().tokensIn).toBe(150)
    expect(slice().tokensOut).toBe(15)
  })
})

describe('how long the session has been working (the status bar\'s run clock)', () => {
  it('starts on the step into running and stops when the session is done', () => {
    vi.useFakeTimers()
    vi.setSystemTime(1_000_000)
    feed({ type: 'session_status', status: 'running' })
    expect(slice().workingSince).toBe(1_000_000)
    feed({ type: 'session_status', status: 'done' })
    expect(slice().workingSince).toBe(0)
  })

  it('is not restarted by a sub-agent\'s run, a repeated running, or a nudge run', () => {
    vi.useFakeTimers()
    vi.setSystemTime(1_000_000)
    feed({ type: 'session_status', status: 'running' })
    vi.setSystemTime(1_060_000)
    feed({ type: 'run_started', task: 'sub', delegation_id: 'd1' })
    feed({ type: 'session_status', status: 'running' })
    feed({ type: 'run_started', task: '[Glyph · plan_missing]' })
    expect(slice().workingSince).toBe(1_000_000)
  })

  it('keeps its start when a plan resumes from a phase stop', () => {
    vi.useFakeTimers()
    vi.setSystemTime(1_000_000)
    feed({ type: 'session_status', status: 'running' })
    feed({ type: 'session_status', status: 'paused' })
    vi.setSystemTime(1_500_000)
    feed({ type: 'session_status', status: 'running' })
    expect(slice().workingSince).toBe(1_000_000)
  })

  it('starts from the main run when no status said so, and a stopped run clears it', () => {
    vi.useFakeTimers()
    vi.setSystemTime(2_000_000)
    feed({ type: 'run_started', task: 'x' })
    expect(slice().workingSince).toBe(2_000_000)
    feed({ type: 'run_error', message: 'boom' })
    expect(slice().workingSince).toBe(0)
  })

  // The engine follows a main run with its nudge runs inside the same queue item: the main run's
  // top-level run_finished, then the nudge's top-level run_started, with no session_status between
  // (the item's one `running` came first, its terminal status comes after the last nudge). To the
  // person that is one piece of work, so the clock keeps its start.
  it('keeps its start across run_finished → a nudge\'s run_started with no status between', () => {
    vi.useFakeTimers()
    vi.setSystemTime(3_000_000)
    feed({ type: 'session_status', status: 'running' })
    feed({ type: 'run_started', task: 'build it' })
    vi.setSystemTime(3_300_000)
    feed({ type: 'run_finished' })
    expect(slice().workingSince).toBe(3_000_000)
    vi.setSystemTime(3_400_000)
    feed({ type: 'run_started', task: '[Glyph · plan_missing]\n…' })
    expect(slice().workingSince).toBe(3_000_000)
  })

  // The stale clock: the terminal session_status never arrived (a dropped message, a resynced tab),
  // so lastStatus stayed `running` and the next item's own `running` took the "same work" branch —
  // inheriting the old start and the old run's behaviour tally. The main run's run_finished moves
  // lastStatus off running, so the next real `running` is new work.
  it('a new running after a lost terminal status starts fresh — clock and tally', () => {
    vi.useFakeTimers()
    vi.setSystemTime(3_000_000)
    feed({ type: 'session_status', status: 'running' })
    feed({ type: 'run_started', task: 'first' })
    feed({ type: 'behaviour_spoke', name: 'read_loop', tokens: 60 })
    feed({ type: 'run_finished' })
    // …the terminal session_status is lost here…
    vi.setSystemTime(9_000_000)
    feed({ type: 'session_status', status: 'running' })
    expect(slice().workingSince).toBe(9_000_000)
    expect(slice().spoken).toEqual([])
  })

  it('a sub-agent\'s run_finished changes nothing about the clock or the status', () => {
    vi.useFakeTimers()
    vi.setSystemTime(3_000_000)
    feed({ type: 'session_status', status: 'running' })
    feed({ type: 'run_finished', delegation_id: 'd1' })
    vi.setSystemTime(3_500_000)
    feed({ type: 'session_status', status: 'running' })          // said again: still the same work
    expect(slice().workingSince).toBe(3_000_000)
  })
})
