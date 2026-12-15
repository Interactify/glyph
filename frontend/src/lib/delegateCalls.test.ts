import { beforeEach, describe, expect, it } from 'vitest'
import { useSessionState } from '../store/sessionState'
import { withoutStartedDelegateCalls } from './delegateCalls'

const SID = 'one-row'
const h = (e: Record<string, unknown>) => useSessionState.getState().handleEvent({ session_id: SID, ...e } as any)
const shown = () => withoutStartedDelegateCalls(useSessionState.getState().slices[SID]!.messages)
const roles = () => shown().map((m) => (m.role === 'tool' ? `tool:${m.tool}:${m.refId}` : `${m.role}:${m.refId ?? ''}`))

beforeEach(() => {
  useSessionState.setState((s) => ({ ...s, slices: { ...s.slices, [SID]: undefined as any } }))
})

describe('a delegate call and its sub-agent are one line', () => {
  it('live: three delegate calls and three reviews read as three lines', () => {
    for (const n of [1, 2, 3]) {
      h({ type: 'tool_call_start', id: `c1_${n}`, tool: 'delegate', args_raw: JSON.stringify({ task: `Review ${n}`, playbook: 'review' }) })
    }
    for (const n of [1, 2, 3]) {
      h({ type: 'delegation_started', id: `d${n}`, employee: '', role: '', task: `Review ${n}`,
          parent_delegation_id: null, playbook: 'review', call_id: `c1_${n}` })
    }
    expect(roles()).toEqual(['subagent:d1', 'subagent:d2', 'subagent:d3'])
  })

  it('reopened: the same, read from the timeline', () => {
    useSessionState.getState().rehydrate(SID, [
      { kind: 'tool', id: 'c1', tool: 'delegate', args_json: '{"task":"Review it"}', ok: 1, result_json: '{}' },
      { kind: 'delegation', id: 'd1', title: 'Review it', playbook: 'review', status: 'done', result: 'fine', call_id: 'c1' },
    ] as any)
    expect(roles()).toEqual(['subagent:d1'])
  })

  it('a call no sub-agent answers keeps its row — nothing else would show it', () => {
    h({ type: 'tool_call_start', id: 'c9', tool: 'delegate', args_raw: '{}' })
    // a sub-agent nothing called (a plan task, a verifier) hides no call
    h({ type: 'delegation_started', id: 'v1', employee: '', role: '', task: 'Verify', parent_delegation_id: null, playbook: 'verify' })
    expect(roles()).toEqual(['tool:delegate:c9', 'subagent:v1'])
  })
})
