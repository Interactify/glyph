import { describe, it, expect, beforeEach } from 'vitest'
import { useSessionState } from './sessionState'

const SID = 'sess1'

// Reset the slices for this session before each test
beforeEach(() => {
  useSessionState.setState((s) => ({ ...s, slices: { ...s.slices, [SID]: undefined as any } }))
})

describe('sessionState delegation handling', () => {
  it('tags activity rows with delegation_id', () => {
    useSessionState.getState().handleEvent({
      type: 'tool_call_start',
      id: 't1',
      tool: 'shell',
      args_raw: '{}',
      delegation_id: 'dlg1',
      session_id: SID,
    } as any)

    const row = useSessionState.getState().slices[SID]?.activity.find((r) => r.id === 't1')
    expect(row).toBeDefined()
    expect(row?.delegation_id).toBe('dlg1')
  })

  it('opens a sub-agent row the moment work is handed over', () => {
    useSessionState.getState().handleEvent({
      type: 'delegation_started',
      id: 'dlg1',
      employee: 'Coder',
      role: 'coder',
      task: 'byg en feature',
      parent_delegation_id: null,
      session_id: SID,
    } as any)

    const slice = useSessionState.getState().slices[SID]
    expect(slice).toBeTruthy()
    const row = slice?.messages.find((m) => m.role === 'subagent' && m.refId === 'dlg1')
    expect(row).toBeDefined()
    expect(row?.content).toContain('byg en feature')
    expect(row?.status).toBe('running')   // visible while it works, not only after
  })

  it('handles delegation_complete without throwing', () => {
    const h = useSessionState.getState().handleEvent
    h({
      type: 'delegation_complete',
      id: 'dlg1',
      ok: true,
      result: 'ok',
      session_id: SID,
    } as any)
    expect(useSessionState.getState()).toBeTruthy()
  })
})

describe("a second opinion's outcome and its note, live and reopened", () => {
  const review = { verdict: 'problems', label: 'same model, fresh context', review: 'Two refuted.', warning: '' }
  const h = (e: any) => useSessionState.getState().handleEvent({ ...e, session_id: SID })
  const slice = () => useSessionState.getState().get(SID)

  it('live: the row keeps the outcome, the note keeps who raised it', () => {
    h({ type: 'delegation_started', id: 'so1', employee: '', role: '', task: 'Second opinion (same model, fresh context)',
        parent_delegation_id: null, playbook: 'second-opinion' })
    h({ type: 'delegation_complete', id: 'so1', ok: true, result: 'Second opinion (…):\n\nTwo refuted.', status: 'done', review })
    h({ type: 'notice', message: 'Second opinion (…):\n\nTwo refuted.', delegation_id: 'so1' })
    h({ type: 'notice', message: 'Context compressed' })
    const rows = slice().messages
    expect(rows.find((m) => m.refId === 'so1')).toMatchObject({ playbook: 'second-opinion', status: 'done', review })
    expect(rows.filter((m) => m.role === 'note').map((m) => m.delegationId)).toEqual(['so1', undefined])
  })

  it('reopened: the same, read from the timeline', () => {
    useSessionState.getState().rehydrate(SID, [
      { kind: 'message', id: 'u', role: 'user', content: 'Plan it.' },
      { kind: 'delegation', id: 'so1', title: 'Second opinion (same model, fresh context)', playbook: 'second-opinion',
        status: 'done', result: 'x', review_json: JSON.stringify(review) },
      { kind: 'message', id: 'a', role: 'assistant', content: 'The plan.' },
      { kind: 'message', id: 'n', role: 'note', content: 'x', delegation_id: 'so1' },
      { kind: 'delegation', id: 'd2', title: 'Research', status: 'done', result: 'y', review_json: '' },
    ] as any)
    const rows = slice().messages
    expect(rows.find((m) => m.refId === 'so1')?.review).toEqual(review)
    expect(rows.find((m) => m.refId === 'd2')?.review).toBeUndefined()
    expect(rows.find((m) => m.role === 'note')?.delegationId).toBe('so1')
  })

  it('the answer it checks rides on the row: from its opening live, and from the row reopened', () => {
    h({ type: 'delegation_started', id: 'so2', employee: '', role: '', task: 'Second opinion (l)',
        parent_delegation_id: null, playbook: 'second-opinion', answer_digest: 'abc' })
    expect(slice().messages.find((m) => m.refId === 'so2')?.answerDigest).toBe('abc')
    useSessionState.setState((st) => ({ ...st, slices: { ...st.slices, [SID]: undefined as any } }))
    useSessionState.getState().rehydrate(SID, [
      // still running when the page was reloaded, or failed: only its answer is on the row
      { kind: 'delegation', id: 'so3', title: 'Second opinion (l)', playbook: 'second-opinion', status: 'running',
        result: '', review_json: JSON.stringify({ answer: 'def' }) },
    ] as any)
    const row = slice().messages.find((m) => m.refId === 'so3')
    expect(row?.answerDigest).toBe('def')
    expect(row?.review).toBeUndefined()
  })
})
