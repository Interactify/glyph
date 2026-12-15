// @vitest-environment jsdom
/**
 * A sub-agent is a thread you can open, not a flood you must read.
 *
 * A plan run produced 2,582 raw thoughts from 95 sub-agents, interleaved into one stream with no
 * visible owner. What the main thread should carry is what each sub-agent DID and how long it took;
 * the detail belongs behind a click. The drill-in already exists (DelegationTreePane, in the right
 * rail) — this puts the summary in the conversation, at the point it happened.
 */
import { describe, it, expect, beforeEach, vi } from 'vitest'
import { render, screen, fireEvent } from '@testing-library/react'
import { useSessionState } from '../store/sessionState'

beforeEach(() => {
  vi.stubGlobal('fetch', vi.fn(async () => ({ json: async () => ({ events: [] }) })) as any)
  useSessionState.setState({ slices: {} })
})

function feed(ev: any) {
  useSessionState.getState().handleEvent({ ...ev, session_id: 's1' })
  return useSessionState.getState().get('s1')
}

const noop = { running: false, onEdit: () => {}, onRegenerate: () => {}, onBranch: () => {} }

describe('a sub-agent in the main thread', () => {
  it('a finished sub-agent becomes one line, not its whole transcript', () => {
    feed({ type: 'delegation_started', id: 'd1', task: 'Build the camera rig scene' })
    const s = feed({ type: 'delegation_complete', id: 'd1', ok: true, result: 'Scene created.' })

    const rows = s.messages.filter((m: any) => m.role === 'subagent')
    expect(rows.length).toBe(1)
    expect(rows[0].content).toContain('Build the camera rig scene')
    expect(rows[0].refId).toBe('d1')
  })

  it('carries how long it ran, which is the other half of "what happened"', () => {
    vi.useFakeTimers()
    try {
      feed({ type: 'delegation_started', id: 'd1', task: 'Long one' })
      vi.advanceTimersByTime(94_000)
      const s = feed({ type: 'delegation_complete', id: 'd1', ok: true, result: '' })
      expect(s.messages.find((m: any) => m.role === 'subagent')?.ms).toBeGreaterThanOrEqual(90_000)
    } finally {
      vi.useRealTimers()
    }
  })

  it('a sub-agent that failed says so', () => {
    feed({ type: 'delegation_started', id: 'd1', task: 'Try something' })
    const s = feed({ type: 'delegation_complete', id: 'd1', ok: false, result: 'could not' })
    expect(s.messages.find((m: any) => m.role === 'subagent')?.status).toBe('error')
  })

  it('is visible while it is still working, not only once it is done', () => {
    const s = feed({ type: 'delegation_started', id: 'd1', task: 'Build the camera rig scene' })
    const rows = s.messages.filter((m: any) => m.role === 'subagent')
    expect(rows.length).toBe(1)
    expect(rows[0].status).toBe('running')
  })

  it('a sub-agent nobody saw start still appears when it finishes', () => {
    const s = feed({ type: 'delegation_complete', id: 'd9', ok: true, result: 'done' })
    expect(s.messages.filter((m: any) => m.role === 'subagent').length).toBe(1)
  })
})

describe('how it reads', () => {
  it('shows the task and the duration, and offers to open', async () => {
    const { Bubble } = await import('./ConversationPane')
    render(<Bubble {...noop} m={{ id: '1', role: 'subagent', content: 'Build the camera rig scene',
                                  refId: 'd1', ms: 94000, status: 'done' } as any} />)
    expect(screen.getByText(/Build the camera rig scene/)).toBeTruthy()
    expect(screen.getByText('1m 34s')).toBeTruthy()
    expect(screen.getByRole('button')).toBeTruthy()
  })

  it('opened, it shows what that sub-agent actually did', async () => {
    const { Bubble } = await import('./ConversationPane')
    const { useDelegations } = await import('../store/delegations')
    vi.spyOn(useDelegations.getState(), 'open').mockImplementation(async (id: string) => {
      useDelegations.setState((s) => ({ openEvents: { ...s.openEvents, [id]: [
        { tool: 'write_file', summary: 'camera_rig.tscn', ok: 1, ms: 40 },
      ] } }))
    })
    render(<Bubble {...noop} m={{ id: '1', role: 'subagent', content: 'Task', refId: 'd1',
                                  ms: 1000, status: 'done' } as any} />)
    fireEvent.click(screen.getAllByRole('button')[0])
    expect(await screen.findByText('write_file')).toBeTruthy()
    expect(screen.getByText(/camera_rig\.tscn/)).toBeTruthy()
  })

  it('clicking it asks for that sub-agent\'s own events', async () => {
    const { Bubble } = await import('./ConversationPane')
    const { useDelegations } = await import('../store/delegations')
    const open = vi.spyOn(useDelegations.getState(), 'open').mockResolvedValue(undefined)

    render(<Bubble {...noop} m={{ id: '1', role: 'subagent', content: 'Task', refId: 'd1',
                                  ms: 1000, status: 'done' } as any} />)
    fireEvent.click(screen.getAllByRole('button')[0])

    expect(open).toHaveBeenCalledWith('d1')
    open.mockRestore()
  })
})

describe('the main thread stops carrying the sub-agent itself', () => {
  // Measured on the real database: one session held 7,004 tool events belonging to sub-agents
  // against 2,569 from every main run in the file put together, and every one of them was a row
  // in the conversation. The steps still reach the right rail and the drill-in — not this stream.
  it("a sub-agent's tool call is not a line in the conversation", () => {
    feed({ type: 'delegation_started', id: 'd1', task: 'Byg noget' })
    const s = feed({ type: 'tool_call_start', id: 't1', tool: 'write_file',
                     args_raw: '{}', delegation_id: 'd1' })

    expect(s.messages.filter((m: any) => m.role === 'tool').length).toBe(0)
    expect(s.activity.length).toBe(1)   // the right rail still has it
  })

  it("the orchestrator's own tool call still is", () => {
    const s = feed({ type: 'tool_call_start', id: 't1', tool: 'shell', args_raw: '{}' })
    expect(s.messages.filter((m: any) => m.role === 'tool').length).toBe(1)
  })

  it("a sub-agent's answer is not put in the orchestrator's mouth", () => {
    feed({ type: 'delegation_started', id: 'd1', task: 'Byg noget' })
    const s = feed({ type: 'assistant_message_complete', content: 'subagenten taler',
                     delegation_id: 'd1' })
    expect(s.messages.filter((m: any) => m.role === 'assistant').length).toBe(0)
  })

  it("a sub-agent's stream does not become the orchestrator's draft", () => {
    feed({ type: 'delegation_started', id: 'd1', task: 'Byg noget' })
    const s = feed({ type: 'assistant_token', delta: 'tænker...', delegation_id: 'd1' })
    expect(s.draft).toBe('')
  })

  it('a reopened session shows the sub-agent, not its transcript', () => {
    useSessionState.getState().rehydrate('s2', [
      { kind: 'message', role: 'user', content: 'gør det', at: '2026-09-12 10:00:00' },
      { kind: 'delegation', id: 'd1', task: 'Byg camera rig', status: 'done',
        result: 'Scene oprettet.', ms: 94000, at: '2026-09-12 10:00:01' },
    ] as any)
    const rows = useSessionState.getState().get('s2').messages
    const sub = rows.find((m: any) => m.role === 'subagent')
    expect(sub?.content).toContain('Byg camera rig')
    expect(sub?.ms).toBe(94000)
    expect(sub?.refId).toBe('d1')
    expect(sub?.status).toBe('done')
  })

  it('a sub-agent still running when the page was reloaded is not marked done', () => {
    useSessionState.getState().rehydrate('s3', [
      { kind: 'delegation', id: 'd1', task: 'I gang', status: 'running', result: '',
        ms: null, at: '2026-09-12 10:00:01' },
    ] as any)
    const sub = useSessionState.getState().get('s3').messages.find((m: any) => m.role === 'subagent')
    expect(sub?.status).toBe('running')
    expect(sub?.ms).toBeUndefined()
  })
})

describe('following one that is still working', () => {
  it('keeps asking for its steps while it runs, and stops when it is closed', async () => {
    vi.useFakeTimers()
    try {
      const { Bubble } = await import('./ConversationPane')
      const { useDelegations } = await import('../store/delegations')
      const open = vi.spyOn(useDelegations.getState(), 'open').mockResolvedValue(undefined)

      render(<Bubble {...noop} m={{ id: '1', role: 'subagent', content: 'I gang', refId: 'd1',
                                    status: 'running' } as any} />)
      expect(open).toHaveBeenCalledTimes(0)                 // folded: nothing is asked for
      fireEvent.click(screen.getAllByRole('button')[0])     // open it to follow along
      expect(open).toHaveBeenCalledTimes(1)

      await vi.advanceTimersByTimeAsync(6_000)
      expect(open.mock.calls.length).toBeGreaterThan(1)

      fireEvent.click(screen.getAllByRole('button')[0])     // collapse it by hand
      // Closing takes one last look — the thread is written the moment it stops — and then stops.
      const afterClose = open.mock.calls.length
      await vi.advanceTimersByTimeAsync(10_000)
      expect(open).toHaveBeenCalledTimes(afterClose)  // no timer left behind
      open.mockRestore()
    } finally {
      vi.useRealTimers()
    }
  })

  it('a finished one is fetched once, once its report is in hand', async () => {
    // Not "once and then left alone": the thread is written when the run flushes, after
    // verification, so a finished sub-agent is asked again until its report is actually there.
    vi.useFakeTimers()
    try {
      const { Bubble } = await import('./ConversationPane')
      const { useDelegations } = await import('../store/delegations')
      const open = vi.spyOn(useDelegations.getState(), 'open').mockImplementation(async (id: string) => {
        useDelegations.setState((st) => ({ openEvents: { ...st.openEvents, [id]: [
          { kind: 'message', role: 'assistant', content: 'Færdig.' },
        ] } }))
      })

      render(<Bubble {...noop} m={{ id: '1', role: 'subagent', content: 'Færdig', refId: 'd1',
                                    ms: 1000, status: 'done' } as any} />)
      fireEvent.click(screen.getAllByRole('button')[0])
      await vi.advanceTimersByTimeAsync(30_000)
      expect(open).toHaveBeenCalledTimes(1)
      open.mockRestore()
    } finally {
      vi.useRealTimers()
    }
  })

  it('a finished one whose report never arrives stops asking after a couple of minutes', async () => {
    vi.useFakeTimers()
    try {
      const { Bubble } = await import('./ConversationPane')
      const { useDelegations } = await import('../store/delegations')
      const open = vi.spyOn(useDelegations.getState(), 'open').mockResolvedValue(undefined)

      render(<Bubble {...noop} m={{ id: '1', role: 'subagent', content: 'Stoppet', refId: 'd1',
                                    ms: 1000, status: 'stopped' } as any} />)
      fireEvent.click(screen.getAllByRole('button')[0])
      await vi.advanceTimersByTimeAsync(10 * 60_000)
      expect(open.mock.calls.length).toBeLessThan(30)
      open.mockRestore()
    } finally {
      vi.useRealTimers()
    }
  })
})

it('a tool result cannot rewrite a sub-agent row that shares its id', () => {
  // refId names two different things now: a tool event on a 'tool' row, a delegation on a
  // 'subagent' row. Only the role tells them apart.
  feed({ type: 'delegation_started', id: 'x1', task: 'Byg noget' })
  const s = feed({ type: 'tool_call_result', id: 'x1', tool: 'shell', ok: false,
                   summary: 'fejlede', result: {}, ms: 5 })
  const sub = s.messages.find((m: any) => m.role === 'subagent')!
  expect(sub.status).toBe('running')
  expect(sub.content).toBe('Byg noget')
})

describe('what the opened thread shows', () => {
  async function open(rows: any[], m: any) {
    const { Bubble } = await import('./ConversationPane')
    const { useDelegations } = await import('../store/delegations')
    vi.spyOn(useDelegations.getState(), 'open').mockImplementation(async (id: string) => {
      useDelegations.setState((st) => ({ openEvents: { ...st.openEvents, [id]: rows } }))
    })
    render(<Bubble {...noop} m={m} />)
    fireEvent.click(screen.getAllByRole('button')[0])
  }

  it("shows what the sub-agent reported, not only what it ran", async () => {
    // The main thread no longer carries the report; if the thread does not show it, the promise
    // that it stays visible to the user is broken.
    await open(
      [{ kind: 'tool', tool: 'write_file', summary: 'camera_rig.tscn', ok: 1, ms: 40 },
       { kind: 'message', role: 'assistant', content: 'Jeg oprettede scenen og testede den.' }],
      { id: '1', role: 'subagent', content: 'Byg rig', refId: 'd1', ms: 1000, status: 'done' },
    )
    expect(await screen.findByText('write_file')).toBeTruthy()
    expect(screen.getByText(/Jeg oprettede scenen og testede den\./)).toBeTruthy()
  })

  it('says so plainly when a sub-agent recorded nothing', async () => {
    await open([], { id: '1', role: 'subagent', content: 'Tom', refId: 'd1', ms: 10, status: 'done' })
    expect(await screen.findByText(/Nothing was recorded/)).toBeTruthy()
  })
})

it('an open row picks up the last steps when the sub-agent finishes', async () => {
  const { Bubble } = await import('./ConversationPane')
  const { useDelegations } = await import('../store/delegations')
  const open = vi.spyOn(useDelegations.getState(), 'open').mockResolvedValue(undefined)
  const row = (status: string, ms?: number) =>
    ({ id: '1', role: 'subagent', content: 'Arbejder', refId: 'd1', status, ms }) as any

  const { rerender } = render(<Bubble {...noop} m={row('running')} />)
  fireEvent.click(screen.getAllByRole('button')[0])                        // opened by hand
  const whileRunning = open.mock.calls.length

  rerender(<Bubble {...noop} m={row('done', 94000)} />)
  expect(open.mock.calls.length).toBeGreaterThan(whileRunning)
  open.mockRestore()
})

describe('what the line is called', () => {
  it('uses the leaf title, not the prompt it was handed', () => {
    useSessionState.getState().rehydrate('s4', [
      { kind: 'delegation', id: 'd1', title: 'Byg camera rig',
        task: 'Components around this task:\n  - core…\n\nByg camera rig\n\nAcceptance: …',
        status: 'done', ms: 5000, at: '2026-09-12 10:00:00' },
    ] as any)
    const sub = useSessionState.getState().get('s4').messages.find((m: any) => m.role === 'subagent')
    expect(sub?.content).toBe('Byg camera rig')
  })

  it('reads the title out of the prompt for the 773 that predate the column', async () => {
    // The real shape, from the database: two prepended blocks, then title, body, acceptance.
    const { labelFromPrompt } = await import('../store/sessionState')
    const prompt = [
      'Components around this task (one level — there are no sub-components):\n  - core (shared): …',
      "You own 'core'. You may create and edit files under:\n  res://core/",
      '01a — Project scaffold, folders, physics layers, boot scene',
      'Create the complete directory skeleton matching the 18 components. Configure project.godot: '
        + 'register named 3D physics layers, set the boot scene, and wire the autoload singletons '
        + 'so every later task has somewhere to put its files.',
      'Acceptance criterion: The full folder skeleton exists…',
      'Interfaces (what this task consumes/produces relative to the other tasks):\nConsumes nothing',
    ].join('\n\n')
    expect(labelFromPrompt(prompt)).toBe('01a — Project scaffold, folders, physics layers, boot scene')

    useSessionState.getState().rehydrate('s5', [
      { kind: 'delegation', id: 'd1', title: '', task: prompt, status: 'done', ms: 5000,
        at: '2026-09-12 10:00:00' },
    ] as any)
    const sub = useSessionState.getState().get('s5').messages.find((m: any) => m.role === 'subagent')
    expect(sub?.content).toBe('01a — Project scaffold, folders, physics layers, boot scene')
  })

  it('still says something for a prompt shaped like nothing in particular', async () => {
    const { labelFromPrompt } = await import('../store/sessionState')
    // No acceptance block: nothing was prepended, so the prompt IS the task — read the front.
    expect(labelFromPrompt('Ryd op i scenen\n\nmere tekst')).toBe('Ryd op i scenen')
    expect(labelFromPrompt('')).toBe('')
  })

  it("a notice a sub-agent raised reaches the conversation too", () => {
    // Reversed on purpose. Filtering it by delegation was consistent with the steps and wrong in
    // practice: a notice is the run-health signal — context filling up, a loop caught, a retry —
    // and there were 134 of them in a session with 7,004 delegated tool events. Not the flood.
    feed({ type: 'delegation_started', id: 'd1', task: 'Opgave' })
    const s = feed({ type: 'notice', message: 'Kontekst komprimeret', delegation_id: 'd1' })
    expect(s.messages.filter((m: any) => m.role === 'note').length).toBe(1)
  })

  it("the orchestrator's own notice still shows", () => {
    const s = feed({ type: 'notice', message: 'Kontekst komprimeret' })
    expect(s.messages.filter((m: any) => m.role === 'note').length).toBe(1)
  })
})

describe('how long it ran, said so a person can read it', () => {
  it('scales from a step to a shift', async () => {
    const { fmtDuration } = await import('./ConversationPane')
    expect(fmtDuration(412)).toBe('412ms')
    expect(fmtDuration(8300)).toBe('8s')
    expect(fmtDuration(94_000)).toBe('1m 34s')
    expect(fmtDuration(1_832_000)).toBe('30m 32s')   // not "1832.0s"
    expect(fmtDuration(8_130_000)).toBe('2h 15m')    // 24 of one run's 68 hours were in sub-agents
    expect(fmtDuration(undefined)).toBe('')
  })
})

describe('a sub-agent whose run did not end normally', () => {
  it('is settled when the run stops, instead of saying "working…" for ever', () => {
    feed({ type: 'delegation_started', id: 'd1', task: 'Byg det' })
    feed({ type: 'delegation_started', id: 'd2', task: 'Færdig' })
    feed({ type: 'delegation_complete', id: 'd2', ok: true, result: '' })
    const s = feed({ type: 'run_error', message: 'the process died' })

    const rows = s.messages.filter((m: any) => m.role === 'subagent')
    expect(rows.find((m: any) => m.refId === 'd1')!.status).toBe('stopped')
    expect(rows.find((m: any) => m.refId === 'd2')!.status).toBe('done')
  })

  it('is settled when the run finishes without ever completing it', () => {
    feed({ type: 'delegation_started', id: 'd1', task: 'Byg det' })
    const s = feed({ type: 'run_finished' })
    expect(s.messages.find((m: any) => m.role === 'subagent')!.status).toBe('stopped')
  })

  it("a sub-agent's own run_finished settles nothing — the plan is still going", () => {
    feed({ type: 'delegation_started', id: 'd1', task: 'Byg det' })
    const s = feed({ type: 'run_finished', delegation_id: 'd1' })
    expect(s.messages.find((m: any) => m.role === 'subagent')!.status).toBe('running')
  })

  it('a stopped row reads as stopped, and does not claim to have failed', async () => {
    const { Bubble } = await import('./ConversationPane')
    render(<Bubble {...noop} m={{ id: '1', role: 'subagent', content: 'Byg det', refId: 'd1',
                                  ms: 94000, status: 'stopped' } as any} />)
    expect(screen.getByText(/stopped/i)).toBeTruthy()
  })
})

describe('opening one that is still working', () => {
  it('shows what it is doing right now, before anything has been persisted', () => {
    // Tool events are written at the END of a run, so a running sub-agent has nothing in the
    // database — the drill-in said "Nothing was recorded for this one" for the exact case the
    // feature is for. The live activity rows carry the delegation id already.
    feed({ type: 'delegation_started', id: 'd1', task: 'Byg det' })
    const s = feed({ type: 'tool_call_start', id: 't1', tool: 'write_file', args_raw: '{}',
                     delegation_id: 'd1' })
    expect(s.activity.filter((r: any) => r.delegation_id === 'd1').length).toBe(1)
  })

  it('a rehydrated sub-agent that finishes later still says how long it ran', () => {
    useSessionState.getState().rehydrate('s6', [
      { kind: 'delegation', id: 'd1', title: 'I gang', status: 'running', task: '',
        at: '2026-09-12 10:00:00' },
    ] as any)
    useSessionState.getState().handleEvent({
      type: 'delegation_complete', id: 'd1', ok: true, result: '', session_id: 's6' } as any)
    const sub = useSessionState.getState().get('s6').messages.find((m: any) => m.role === 'subagent')
    expect(sub?.status).toBe('done')
    expect(sub?.ms).toBeGreaterThan(0)
  })
})

it("shows a sub-agent's own reasoning, which nothing else can reach any more", async () => {
  const { Bubble } = await import('./ConversationPane')
  const { useDelegations } = await import('../store/delegations')
  vi.spyOn(useDelegations.getState(), 'open').mockImplementation(async (id: string) => {
    useDelegations.setState((st) => ({ openEvents: { ...st.openEvents, [id]: [
      { kind: 'message', role: 'assistant', content: 'Scenen er bygget.',
        reasoning: 'Først tjekkede jeg om filen fandtes' },
    ] } }))
  })
  render(<Bubble {...noop} m={{ id: '1', role: 'subagent', content: 'Byg', refId: 'd1',
                                ms: 1000, status: 'done' } as any} />)
  fireEvent.click(screen.getAllByRole('button')[0])
  expect(await screen.findByText(/Scenen er bygget\./)).toBeTruthy()
  expect(screen.getByText(/Først tjekkede jeg om filen fandtes/)).toBeTruthy()
})

describe('a session that stopped running without saying so per sub-agent', () => {
  it('settles its sub-agents when the session leaves the running state', () => {
    feed({ type: 'delegation_started', id: 'd1', task: 'Byg det' })
    const s = feed({ type: 'session_status', status: 'error' })
    expect(s.messages.find((m: any) => m.role === 'subagent')!.status).toBe('stopped')
  })

  it('leaves them alone while the session is still running', () => {
    feed({ type: 'delegation_started', id: 'd1', task: 'Byg det' })
    const s = feed({ type: 'session_status', status: 'running' })
    expect(s.messages.find((m: any) => m.role === 'subagent')!.status).toBe('running')
  })

  it('a reopened session shows one that was settled, with the time its steps took', () => {
    useSessionState.getState().rehydrate('s7', [
      { kind: 'delegation', id: 'd1', title: 'Døde undervejs', status: 'stopped', ms: 94000,
        at: '2026-09-12 10:00:00' },
    ] as any)
    const sub = useSessionState.getState().get('s7').messages.find((m: any) => m.role === 'subagent')
    expect(sub?.status).toBe('stopped')
    expect(sub?.ms).toBe(94000)
  })

  it('and one whose duration nobody knows simply does not claim one', () => {
    useSessionState.getState().rehydrate('s8', [
      { kind: 'delegation', id: 'd1', title: 'Døde undervejs', status: 'stopped', ms: null,
        at: '2026-09-12 10:00:00' },
    ] as any)
    const sub = useSessionState.getState().get('s8').messages.find((m: any) => m.role === 'subagent')
    expect(sub?.status).toBe('stopped')
    expect(sub?.ms).toBeUndefined()
  })
})

describe("the one path left to a sub-agent's screenshot", () => {
  it('offers it as a link, pointing at that sub-agent\'s own session and tool id', async () => {
    const { Bubble } = await import('./ConversationPane')
    const { useDelegations } = await import('../store/delegations')
    vi.spyOn(useDelegations.getState(), 'open').mockImplementation(async (id: string) => {
      useDelegations.setState((st) => ({ openEvents: { ...st.openEvents, [id]: [
        { kind: 'tool', id: 't9', session_id: 's1', tool: 'browser', summary: 'forsiden',
          ok: 1, ms: 40, has_screenshot: 1 },
      ] } }))
    })
    render(<Bubble {...noop} m={{ id: '1', role: 'subagent', content: 'Kig', refId: 'd1',
                                  ms: 1000, status: 'done' } as any} />)
    fireEvent.click(screen.getAllByRole('button')[0])
    const link = await screen.findByText('view screenshot')
    expect(link.getAttribute('href')).toContain('/api/sessions/s1/screenshots/t9.png')
  })

  it('shows no link for a step that took none', async () => {
    const { Bubble } = await import('./ConversationPane')
    const { useDelegations } = await import('../store/delegations')
    vi.spyOn(useDelegations.getState(), 'open').mockImplementation(async (id: string) => {
      useDelegations.setState((st) => ({ openEvents: { ...st.openEvents, [id]: [
        { kind: 'tool', id: 't9', session_id: 's1', tool: 'shell', summary: '', ok: 1 },
      ] } }))
    })
    render(<Bubble {...noop} m={{ id: '1', role: 'subagent', content: 'Kør', refId: 'd1',
                                  ms: 1000, status: 'done' } as any} />)
    fireEvent.click(screen.getAllByRole('button')[0])
    await screen.findByText('shell')
    expect(screen.queryByText('view screenshot')).toBeNull()
  })
})

it('opening one that is still running shows what it is doing, with nothing yet persisted', async () => {
  const { Bubble } = await import('./ConversationPane')
  const { useDelegations } = await import('../store/delegations')
  // Tool events are written when a run ENDS, so the server has nothing for it yet.
  vi.spyOn(useDelegations.getState(), 'open').mockImplementation(async (id: string) => {
    useDelegations.setState((st) => ({ openEvents: { ...st.openEvents, [id]: [] } }))
  })
  feed({ type: 'delegation_started', id: 'd1', task: 'Byg camera rig' })
  feed({ type: 'tool_call_start', id: 't1', tool: 'write_file', args_raw: '{}', delegation_id: 'd1' })
  useSessionState.getState().handleEvent({ type: 'tool_call_result', id: 't1', tool: 'write_file',
    ok: true, summary: 'camera_rig.tscn', result: {}, ms: 40, delegation_id: 'd1',
    session_id: 's1' } as any)

  render(<Bubble {...noop} sessionId="s1"
                 m={{ id: '1', role: 'subagent', content: 'Byg camera rig', refId: 'd1',
                      status: 'running' } as any} />)
  fireEvent.click(screen.getAllByRole('button')[0])
  expect(await screen.findByText('write_file')).toBeTruthy()
  expect(screen.getByText(/camera_rig\.tscn/)).toBeTruthy()
  expect(screen.queryByText(/Nothing was recorded/)).toBeNull()
})

describe('what survives a reload', () => {
  it("the project lead's commentary is still there", () => {
    // It is persisted as its own role precisely so a night away leaves something to read, and
    // rehydrate had no branch for it — so it lived only in the open socket after all.
    useSessionState.getState().rehydrate('s11', [
      { kind: 'message', role: 'lead', content: 'Tre opgaver i træk er blokeret på det samme.',
        at: '2026-09-12 10:00:00' },
    ] as any)
    const m = useSessionState.getState().get('s11').messages.find((x: any) => x.role === 'lead')
    expect(m?.content).toContain('Tre opgaver i træk')
  })

  it('a warning raised inside a sub-agent is in the conversation, not only in its thread', () => {
    feed({ type: 'delegation_started', id: 'd1', task: 'Byg' })
    const s = feed({ type: 'notice', message: '⚠ Konteksten er ved at være fuld',
                     delegation_id: 'd1' })
    expect(s.messages.some((m: any) => m.role === 'note' && m.content.includes('Konteksten'))).toBe(true)
  })
})

it('a sub-agent you stopped is not ticked as finished', () => {
  feed({ type: 'delegation_started', id: 'd1', task: 'Byg' })
  const s = feed({ type: 'delegation_complete', id: 'd1', ok: true, status: 'stopped',
                   result: '⏹ Stopped by user.' })
  expect(s.messages.find((m: any) => m.role === 'subagent')!.status).toBe('stopped')
})

it('an older server that sends no status still behaves as it did', () => {
  feed({ type: 'delegation_started', id: 'd1', task: 'Byg' })
  const s = feed({ type: 'delegation_complete', id: 'd1', ok: true, result: 'ok' })
  expect(s.messages.find((m: any) => m.role === 'subagent')!.status).toBe('done')
})

it("renders a sub-agent's report as Markdown, with its thinking in the bounded panel above it", async () => {
  // Waine, 26/9: the verifier's report showed literal `##`/`**` behind two blank lines, and 236k
  // characters of thinking ran on below it as one 60,000px block.
  const { Bubble } = await import('./ConversationPane')
  const { useDelegations } = await import('../store/delegations')
  vi.spyOn(useDelegations.getState(), 'open').mockImplementation(async (id: string) => {
    useDelegations.setState((st) => ({ openEvents: { ...st.openEvents, [id]: [
      { kind: 'message', role: 'assistant', content: '\n\n## What was promised\n**HARD REGRESSION**',
        reasoning: 'Let me start by looking at the workspace.' },
    ] } }))
  })
  render(<Bubble {...noop} m={{ id: '1', role: 'subagent', content: 'Verify', refId: 'd2',
                                ms: 1000, status: 'done' } as any} />)
  fireEvent.click(screen.getAllByRole('button')[0])
  const heading = await screen.findByRole('heading', { name: 'What was promised' })
  expect(screen.getByText('HARD REGRESSION').tagName).toBe('STRONG')
  expect(screen.queryByText(/## What was promised/)).toBeNull()
  const panel = screen.getByRole('button', { name: /Reasoning/ })
  expect(panel.compareDocumentPosition(heading) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy()
  expect(screen.getByText(/Let me start by looking/).className).toContain('max-h-72')
})
