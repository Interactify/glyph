import { describe, it, expect, beforeEach, vi } from 'vitest'
import { useWaiting } from './needsYou'
import { useOverview } from './overview'

beforeEach(() => {
  useWaiting.setState({ bySession: {}, seq: 0, at: {} })
  useOverview.setState({ projects: [], paused: true })
})

describe('who needs you, for every project (C4 final fix I4)', () => {
  it('the overview seeds the count of every project, and replaces what it no longer lists', async () => {
    useWaiting.getState().set('gone', 'p9', 1)
    vi.stubGlobal('fetch', vi.fn(async () => ({ json: async () => ({ paused: false, projects: [
      { id: 'p1', name: 'A', running: [], queued: 0, needs_you: [{ session_id: 's1', title: 'one', count: 2 }] },
      { id: 'p2', name: 'B', running: [], queued: 0, needs_you: [] },
    ] }) }) as any))
    await useOverview.getState().load()
    expect(useWaiting.getState().bySession).toEqual({ s1: { project_id: 'p1', count: 2 } })
    expect(useOverview.getState().projects[0].needs_you).toEqual([{ session_id: 's1', title: 'one', count: 2 }])
  })

  it('an event that arrives while the overview is loading is not undone by it', async () => {
    let answer: (v: unknown) => void = () => {}
    vi.stubGlobal('fetch', vi.fn(() => new Promise((r) => { answer = r })) as any)
    const loading = useOverview.getState().load()
    useWaiting.getState().set('s1', 'p1', 1)           // newer than the snapshot being fetched
    answer({ json: async () => ({ paused: false, projects: [{ id: 'p1', name: 'A', running: [], queued: 0, needs_you: [] }] }) })
    await loading
    expect(useWaiting.getState().bySession.s1).toEqual({ project_id: 'p1', count: 1 })
  })

  it('counts a project from all its sessions', () => {
    useWaiting.getState().set('s1', 'p1', 2)
    useWaiting.getState().set('s2', 'p1', 1)
    useWaiting.getState().set('s3', 'p2', 4)
    expect(useWaiting.getState().projectCount('p1')).toBe(3)
    expect(useWaiting.getState().projectCount('p3')).toBe(0)
  })
})
