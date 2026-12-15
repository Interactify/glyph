// @vitest-environment jsdom
/**
 * The project lead's voice in the chat.
 *
 * A plan run produced 2,582 `thought` messages against 9 from the user, from 95 sub-agents, rendered
 * as one undifferentiated stream. The lead note is the opposite: one voice, at task boundaries,
 * saying what it makes of the record. It must not look like the machine's own status notices — a
 * Notice is Glyph telling you what it did, and this is somebody telling you what they think of it.
 */
import { describe, it, expect, beforeEach, vi } from 'vitest'
import { render, screen } from '@testing-library/react'
import { useSessions } from '../store/sessions'
import { useSessionState } from '../store/sessionState'

beforeEach(() => {
  vi.stubGlobal('fetch', vi.fn(async () => ({ json: async () => ({}) })) as any)
  useSessions.setState({ sessions: [], selectedId: 's1' })
})

function feed(ev: any) {
  useSessionState.getState().handleEvent({ ...ev, session_id: 's1' })
  return useSessionState.getState().get('s1')
}

describe('the lead note', () => {
  it('becomes a message of its own, not a system notice', () => {
    const s = feed({ type: 'lead_note', comment: 'The camera subtree keeps being divided.',
                     outcome: 'split', task: '03a — Camera', halt: false })
    const last = s.messages[s.messages.length - 1]
    expect(last.role).toBe('lead')
    expect(last.content).toContain('keeps being divided')
  })

  it('carries what it was about, so the thread can be followed', () => {
    const s = feed({ type: 'lead_note', comment: 'Third time.', outcome: 'split',
                     task: '03a — Camera', halt: false })
    const last = s.messages[s.messages.length - 1]
    expect(last.task).toBe('03a — Camera')
    expect(last.outcome).toBe('split')
  })

  it('marks a halt, because that is the one you must not scroll past', () => {
    const s = feed({ type: 'lead_note', comment: 'Stopping — the meter is wrong, not the tasks.',
                     outcome: 'split', task: 'x', halt: true })
    expect(s.messages[s.messages.length - 1].halt).toBe(true)
  })

  it('an empty comment never becomes a message', () => {
    const before = useSessionState.getState().get('s1').messages.length
    const s = feed({ type: 'lead_note', comment: '   ', outcome: 'done', task: 'x', halt: false })
    expect(s.messages.length).toBe(before)
  })
})

const noop = { running: false, onEdit: () => {}, onRegenerate: () => {}, onBranch: () => {} }

describe('how it reads', () => {
  it('is rendered as a voice, with what it was about', async () => {
    const { Bubble } = await import('./ConversationPane')
    render(<Bubble {...noop} m={{ id: '1', role: 'lead', content: 'Third identical split.',
                                  task: '03a — Camera', outcome: 'split', halt: false } as any} />)
    expect(screen.getByText(/Third identical split/)).toBeTruthy()
    expect(screen.getByText(/03a — Camera/)).toBeTruthy()
  })

  it('a halt is visually distinct from an ordinary note', async () => {
    const { Bubble } = await import('./ConversationPane')
    const { container } = render(<Bubble {...noop} m={{ id: '1', role: 'lead', content: 'Stopping.',
                                                        task: 'x', outcome: 'split', halt: true } as any} />)
    expect(container.innerHTML).toMatch(/danger|warn/i)
  })
})
