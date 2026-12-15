import { describe, it, expect, vi } from 'vitest'

describe('scope store', () => {
  it('load populates dimensions from api.getScope', async () => {
    const fakeDim = { key: 'topic', label: 'Topic', status: 'covered', value: 'finance' }
    vi.stubGlobal('fetch', vi.fn(async (_u: string) => ({
      json: async () => ({ dimensions: [fakeDim] }),
    }) as any))
    const { useScope } = await import('./scope')
    useScope.setState({ dimensions: [], sessionId: null })
    await useScope.getState().load('ses1')
    expect(useScope.getState().dimensions).toEqual([fakeDim])
    expect(useScope.getState().sessionId).toBe('ses1')
  })

  it('getScope hits the correct endpoint', async () => {
    const { api } = await import('../lib/api')
    const calls: string[] = []
    vi.stubGlobal('fetch', vi.fn(async (u: string) => {
      calls.push(u); return { json: async () => ({ dimensions: [] }) } as any
    }))
    await api.getScope('ses42')
    expect(calls.some((c) => c.includes('/api/sessions/ses42/scope'))).toBe(true)
  })
})
