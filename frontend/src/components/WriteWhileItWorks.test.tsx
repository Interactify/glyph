// @vitest-environment jsdom
/**
 * You can write to it while it works.
 *
 * The whole path was built — POST /api/sessions/{id}/tasks calls engine.user_said, which puts the
 * message in the interjection box when a plan is running and answers it at the next task boundary,
 * or queues it as the next task otherwise — and then the composer was left `disabled={running}`
 * with the Send button replaced by Stop. There was no way to type at all: a feature reachable from
 * nowhere, which is the third time this week.
 */
import { describe, it, expect, beforeEach, vi } from 'vitest'
import { render, screen, fireEvent, act } from '@testing-library/react'
import { ConversationPane } from './ConversationPane'
import { useSessionState } from '../store/sessionState'
import { useSessions } from '../store/sessions'
import { useParts } from '../store/parts'
import { api } from '../lib/api'

const noop = () => {}

const composer = () =>
  screen.getAllByRole('textbox').find((e) => e.tagName === 'TEXTAREA') as HTMLTextAreaElement

function pane(props: Partial<Record<string, unknown>> = {}) {
  return render(
    <ConversationPane
      sessionId="s1" projectId="p1" title="T" disabled={false}
      onSend={(props.onSend as any) ?? noop} onStop={(props.onStop as any) ?? noop}
      onExport={noop} onEdit={noop} onRegenerate={noop} onBranch={noop}
      category="" onSetCategory={noop}
    />,
  )
}

beforeEach(() => {
  vi.restoreAllMocks()
  vi.spyOn(api, 'getParts').mockResolvedValue({ parts: [] })
  useParts.setState({ parts: [], selectedId: null, loading: false })
  useSessions.setState({ sessions: [], selectedId: null })
  useSessionState.setState({ slices: {} })
})

function startRunning() {
  useSessionState.getState().handleEvent({ type: 'run_started', task: 'Execute the plan.',
                                           session_id: 's1' } as any)
}

describe('the composer while the agent is working', () => {
  it('lets you type', () => {
    startRunning()
    pane()
    const ta = composer()
    expect(ta.disabled).toBe(false)
  })

  it('invites you to write, rather than saying it is busy', () => {
    startRunning()
    pane()
    const ta = composer()
    expect(ta.placeholder).not.toMatch(/Agent is working/)
    expect(ta.placeholder).toMatch(/write/i)
    // And it does NOT promise which of the two things will happen: only the server knows whether a
    // message lands at the next task boundary or becomes the next task. That is said back after.
    expect(ta.placeholder).not.toMatch(/boundary/i)
  })

  it('offers Send as well as Stop', () => {
    startRunning()
    pane()
    expect(screen.getByRole('button', { name: 'Send' })).toBeTruthy()
    expect(screen.getByText('Stop')).toBeTruthy()
  })

  it('actually sends it', () => {
    const sent: string[] = []
    startRunning()
    pane({ onSend: (t: string) => sent.push(t) })
    const ta = composer()
    fireEvent.change(ta, { target: { value: 'Er kameraet færdigt?' } })
    fireEvent.click(screen.getByRole('button', { name: 'Send' }))
    expect(sent).toEqual(['Er kameraet færdigt?'])
  })

  it('sends on Enter, the way it does when idle', () => {
    const sent: string[] = []
    startRunning()
    pane({ onSend: (t: string) => sent.push(t) })
    const ta = composer()
    fireEvent.change(ta, { target: { value: 'Hvordan går det?' } })
    fireEvent.keyDown(ta, { key: 'Enter' })
    expect(sent).toEqual(['Hvordan går det?'])
  })

  it('still refuses when there is no session', () => {
    render(
      <ConversationPane
        sessionId={null} projectId="p1" title="T" disabled={true}
        onSend={noop} onStop={noop} onExport={noop} onEdit={noop} onRegenerate={noop}
        onBranch={noop} category="" onSetCategory={noop}
      />,
    )
    expect((composer()).disabled).toBe(true)
  })
})

describe('what it tells you happened to the message', () => {
  it('says it will be answered when the run took it as a question', async () => {
    vi.spyOn(api, 'enqueueTask').mockResolvedValue({ ok: true, answered_during_run: true } as any)
    const { sendInto } = await import('../lib/sendMessage')

    await sendInto('s1', 'Er kameraet færdigt?')

    const notes = useSessionState.getState().get('s1').messages.filter((m: any) => m.role === 'note')
    // The running conversation takes it: at once when a slot is free, at its next step otherwise.
    expect(notes.some((n: any) => /answered while it works/i.test(n.content))).toBe(true)
  })

  it('says it is queued when the run could not take it as a question', async () => {
    vi.spyOn(api, 'enqueueTask').mockResolvedValue({ ok: true, answered_during_run: false } as any)
    const { sendInto } = await import('../lib/sendMessage')

    await sendInto('s1', 'Tilføj dark mode')

    const notes = useSessionState.getState().get('s1').messages.filter((m: any) => m.role === 'note')
    expect(notes.some((n: any) => /queued/i.test(n.content))).toBe(true)
  })

  it('says nothing at all for an ordinary message to an idle session', async () => {
    vi.spyOn(api, 'enqueueTask').mockResolvedValue({ ok: true } as any)
    const { sendInto } = await import('../lib/sendMessage')

    await sendInto('s1', 'Byg det her')

    expect(useSessionState.getState().get('s1').messages.filter((m: any) => m.role === 'note')).toEqual([])
  })
})

describe('the paperclip beside it', () => {
  it('is usable while it works — the files survive, because a message carrying them is queued', () => {
    startRunning()
    pane()
    const clip = [...document.querySelectorAll('button')]
      .find((b) => b.querySelector('svg') && /attach/i.test(b.getAttribute('title') || ''))
    expect(clip).toBeTruthy()
    expect((clip as HTMLButtonElement).disabled).toBe(false)
  })

  it('is off when there is no session at all', () => {
    render(
      <ConversationPane sessionId={null} projectId="p1" title="T" disabled={true}
        onSend={noop} onStop={noop} onExport={noop} onEdit={noop} onRegenerate={noop}
        onBranch={noop} category="" onSetCategory={noop} />,
    )
    const clip = [...document.querySelectorAll('button')]
      .find((b) => /attach/i.test(b.getAttribute('title') || ''))
    expect((clip as HTMLButtonElement).disabled).toBe(true)
  })
})
