import { describe, it, expect, vi, beforeEach } from 'vitest'
import { api } from '../lib/api'
import { useVerify } from './verify'

beforeEach(() => useVerify.setState({ report: null, escalations: [] }))

describe('verify store', () => {
  it('sets the latest report', () => {
    useVerify.getState().setReport({ ok: true, report: 'all good' })
    expect(useVerify.getState().report).toEqual({ ok: true, report: 'all good' })
  })

  it('override resolves the escalation via the escalation endpoint', async () => {
    const spy = vi.spyOn(api, 'resolveEscalation').mockResolvedValue(undefined as never)
    useVerify.getState().addEscalation({ id: 'e1', feedback: 'build broke' })
    await useVerify.getState().resolveEscalation('e1', 'override')
    expect(spy).toHaveBeenCalledWith('e1', 'override')
    expect(useVerify.getState().escalations).toHaveLength(0)
  })

  it('retry resolves with the retry decision and clears the card', async () => {
    const spy = vi.spyOn(api, 'resolveEscalation').mockResolvedValue(undefined as never)
    useVerify.getState().addEscalation({ id: 'e3', feedback: 'still broken' })
    await useVerify.getState().resolveEscalation('e3', 'retry')
    expect(spy).toHaveBeenCalledWith('e3', 'retry')
    expect(useVerify.getState().escalations).toHaveLength(0)
  })

  it('stop resolves with the stop decision', async () => {
    const spy = vi.spyOn(api, 'resolveEscalation').mockResolvedValue(undefined as never)
    useVerify.getState().addEscalation({ id: 'e2', feedback: 'x' })
    await useVerify.getState().resolveEscalation('e2', 'stop')
    expect(spy).toHaveBeenCalledWith('e2', 'stop')
  })
})
