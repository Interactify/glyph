// @vitest-environment jsdom
/**
 * You have to be able to watch a sub-agent think.
 *
 * During a plan run EVERY token is a sub-agent's, and those were filtered out of the conversation's
 * draft so they would stop flooding it. Nothing was put in their place, so the live view became
 * "agent thinking…" and an elapsed counter, for hours. "Jeg kan ikke se hvad den tænker."
 *
 * The stream belongs to the sub-agent, so it belongs in the sub-agent's row: live while it works —
 * on the folded line as it happens, and in full when you open the row.
 */
import { describe, it, expect, beforeEach, vi } from 'vitest'
import { render, screen, act } from '@testing-library/react'
import { useSessionState } from '../store/sessionState'
import { useDelegations } from '../store/delegations'
import { api } from '../lib/api'
import { Bubble } from './ConversationPane'

const noop = { running: false, onEdit: () => {}, onRegenerate: () => {}, onBranch: () => {} }

beforeEach(() => {
  vi.restoreAllMocks()
  vi.spyOn(api, 'delegationEvents').mockResolvedValue([] as any)
  useSessionState.setState({ slices: {} })
  useDelegations.setState({ bySession: {}, openEvents: {}, openError: {} } as any)
})

function feed(ev: any) {
  useSessionState.getState().handleEvent({ ...ev, session_id: 's1' })
  return useSessionState.getState().get('s1')
}

describe('what a sub-agent is thinking, while it thinks it', () => {
  it('is kept, per sub-agent', () => {
    feed({ type: 'delegation_started', id: 'd1', task: 'Byg scenen' })
    feed({ type: 'assistant_token', delta: 'Jeg kigger på ', delegation_id: 'd1' })
    const s = feed({ type: 'assistant_token', delta: 'kameraet først.', delegation_id: 'd1' })
    expect(s.subagentDraft?.d1).toBe('Jeg kigger på kameraet først.')
    expect(s.draft).toBe('')          // and still not in the orchestrator's mouth
  })

  it("keeps its reasoning apart from its answer", () => {
    feed({ type: 'delegation_started', id: 'd1', task: 'Byg scenen' })
    feed({ type: 'reasoning_token', delta: 'lad mig tænke', delegation_id: 'd1' })
    const s = feed({ type: 'assistant_token', delta: 'Jeg skriver filen', delegation_id: 'd1' })
    expect(s.subagentReasoning?.d1).toBe('lad mig tænke')
    expect(s.subagentDraft?.d1).toBe('Jeg skriver filen')
  })

  it('is cleared when that sub-agent finishes, so the row is not haunted by it', () => {
    feed({ type: 'delegation_started', id: 'd1', task: 'Byg scenen' })
    feed({ type: 'assistant_token', delta: 'tænker...', delegation_id: 'd1' })
    const s = feed({ type: 'delegation_complete', id: 'd1', ok: true, result: '' })
    expect(s.subagentDraft?.d1 || '').toBe('')
  })

  it('two sub-agents do not share one stream', () => {
    feed({ type: 'delegation_started', id: 'd1', task: 'A' })
    feed({ type: 'delegation_started', id: 'd2', task: 'B' })
    feed({ type: 'assistant_token', delta: 'A tænker', delegation_id: 'd1' })
    const s = feed({ type: 'assistant_token', delta: 'B tænker', delegation_id: 'd2' })
    expect(s.subagentDraft?.d1).toBe('A tænker')
    expect(s.subagentDraft?.d2).toBe('B tænker')
  })

  it('shows it in the row, without being asked', async () => {
    feed({ type: 'delegation_started', id: 'd1', task: 'Byg scenen' })
    feed({ type: 'assistant_token', delta: 'Jeg kigger på kameraet først.', delegation_id: 'd1' })
    await act(async () => {
      render(<Bubble {...noop} sessionId="s1"
        m={{ id: '1', role: 'subagent', content: 'Byg scenen', refId: 'd1',
             status: 'running' } as any} />)
    })
    expect(screen.getByText(/Jeg kigger på kameraet først/)).toBeTruthy()
  })

  it('a finished one stays one line until you ask', async () => {
    await act(async () => {
      render(<Bubble {...noop} sessionId="s1"
        m={{ id: '1', role: 'subagent', content: 'Færdig', refId: 'd9', ms: 1000,
             status: 'done' } as any} />)
    })
    expect(screen.queryByText(/Nothing was recorded/)).toBeNull()
    expect(screen.queryByText(/Opening/)).toBeNull()
  })
})
