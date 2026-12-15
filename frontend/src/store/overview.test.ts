import { describe, it, expect, vi, beforeEach } from 'vitest'
import { useOverview } from './overview'

beforeEach(() => useOverview.setState({ projects: [], paused: true }))

describe('overview store', () => {
  it('loads projects + paused', async () => {
    vi.stubGlobal('fetch', vi.fn(async () => ({ json: async () => ({ projects: [{ id: 'p1', name: 'Co', running: [], queued: 0 }], paused: false }) }) as any))
    await useOverview.getState().load()
    expect(useOverview.getState().paused).toBe(false)
    expect(useOverview.getState().projects[0].name).toBe('Co')
  })
})
