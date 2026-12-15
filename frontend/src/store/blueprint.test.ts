import { describe, it, expect, vi } from 'vitest'

describe('blueprint store', () => {
  it('load populates nodes from api.getBlueprint', async () => {
    const fakeNode = { id: 'n1', title: 'Node 1', status: 'todo', acceptance: '', interfaces: '', parent: null, children: [] }
    vi.stubGlobal('fetch', vi.fn(async (_u: string) => ({
      json: async () => ({ nodes: [fakeNode] }),
    }) as any))
    const { useBlueprint } = await import('./blueprint')
    useBlueprint.setState({ nodes: [], sessionId: null })
    await useBlueprint.getState().load('ses1')
    expect(useBlueprint.getState().nodes).toEqual([fakeNode])
    expect(useBlueprint.getState().sessionId).toBe('ses1')
  })

  it('getBlueprint hits the correct endpoint', async () => {
    const { api } = await import('../lib/api')
    const calls: string[] = []
    vi.stubGlobal('fetch', vi.fn(async (u: string) => {
      calls.push(u); return { json: async () => ({ nodes: [] }) } as any
    }))
    await api.getBlueprint('ses42')
    expect(calls.some((c) => c.includes('/api/sessions/ses42/blueprint'))).toBe(true)
  })
})
