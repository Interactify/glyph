// @vitest-environment jsdom
import { describe, it, expect, beforeEach, afterEach, vi } from 'vitest'
import { render, act } from '@testing-library/react'
import { useSessionState } from '../store/sessionState'
import { useDelegations } from '../store/delegations'
import { api } from '../lib/api'
import { SubagentThread } from './ConversationPane'

beforeEach(() => {
  vi.useFakeTimers()
  useSessionState.setState({ slices: {} })
  useDelegations.setState({ bySession: {}, openEvents: {}, openError: {} } as any)
})
afterEach(() => { vi.useRealTimers(); vi.restoreAllMocks() })

describe('one sub-agent shown twice is read once', () => {
  it('the row in the conversation and the strip\'s drawer share one poll', async () => {
    const read = vi.spyOn(api, 'delegationEvents').mockResolvedValue([] as any)
    vi.spyOn(api, 'delegationBehaviours').mockResolvedValue([] as any)
    const m = { id: 'r1', role: 'subagent', content: 'Write tests', refId: 'd1', status: 'running', at: 1 } as any
    render(<><SubagentThread m={m} sessionId="s1" /><SubagentThread m={m} sessionId="s1" /></>)
    await act(async () => { await vi.advanceTimersByTimeAsync(15_000) })
    expect(read).toHaveBeenCalledTimes(4)   // once on opening, then every 5 s — not twice each
  })

  it('the poll carries on while one of the two is still open', async () => {
    const read = vi.spyOn(api, 'delegationEvents').mockResolvedValue([] as any)
    vi.spyOn(api, 'delegationBehaviours').mockResolvedValue([] as any)
    const m = { id: 'r1', role: 'subagent', content: 'Write tests', refId: 'd1', status: 'running', at: 1 } as any
    const { rerender } = render(<><SubagentThread m={m} sessionId="s1" /><SubagentThread m={m} sessionId="s1" /></>)
    rerender(<><SubagentThread m={m} sessionId="s1" /></>)
    read.mockClear()
    await act(async () => { await vi.advanceTimersByTimeAsync(10_000) })
    expect(read).toHaveBeenCalledTimes(2)
  })
})
