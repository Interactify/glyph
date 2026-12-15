import { describe, it, expect, vi } from 'vitest'

describe('processes store', () => {
  it('applyEvent moves a process from running to history on exit', async () => {
    const { useProcesses } = await import('./processes')
    useProcesses.setState({ running: [], history: [] })
    useProcesses.getState().applyEvent({ id: 'p1', status: 'running', command: 'x' } as any)
    expect(useProcesses.getState().running.map((r) => r.id)).toEqual(['p1'])
    useProcesses.getState().applyEvent({ id: 'p1', status: 'exited', command: 'x' } as any)
    expect(useProcesses.getState().running).toEqual([])
    expect(useProcesses.getState().history.map((r) => r.id)).toEqual(['p1'])
  })

  it('getProcesses hits the endpoint', async () => {
    const { api } = await import('../lib/api')
    const calls: string[] = []
    vi.stubGlobal('fetch', vi.fn(async (u: string) => {
      calls.push(u); return { json: async () => ({ running: [], history: [] }) } as any
    }))
    await api.getProcesses()
    expect(calls.some((c) => c.includes('/api/processes'))).toBe(true)
  })
})
