import { describe, it, expect, vi, beforeEach } from 'vitest'
import { api } from '../lib/api'
import { useDelegations } from './delegations'

beforeEach(() => useDelegations.setState({ bySession: {}, openEvents: {} }))

describe('delegations store', () => {
  it('load fetches delegations for a session', async () => {
    vi.spyOn(api, 'listDelegations').mockResolvedValue([
      { id: 'd1', session_id: 's1', employee_id: 'e1', parent_delegation_id: null, task: 'byg', status: 'done', result: 'ok' },
    ] as any)
    await useDelegations.getState().load('s1')
    expect(useDelegations.getState().bySession['s1'][0].id).toBe('d1')
  })
  it('open fetches a delegations events', async () => {
    vi.spyOn(api, 'delegationEvents').mockResolvedValue([{ tool: 'shell', ok: 1 }] as any)
    await useDelegations.getState().open('d1')
    expect(useDelegations.getState().openEvents['d1']).toHaveLength(1)
  })
})
