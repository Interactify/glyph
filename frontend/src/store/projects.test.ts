import { describe, it, expect, beforeEach, vi } from 'vitest'

vi.mock('../lib/api', () => ({
  api: {
    getProjects: vi.fn(async () => [
      { id: 'p1', name: 'A', role: '' },
      { id: 'p2', name: 'B', role: '' },
    ]),
    createProject: vi.fn(async (name: string) => ({ id: 'pNew', name, role: '' })),
    deleteProject: vi.fn(async () => undefined),
  },
}))

import { useProjects } from './projects'
import { api } from '../lib/api'

beforeEach(() => useProjects.setState({ projects: [], selectedId: null }))

describe('projects store', () => {
  it('selects the first project after load', async () => {
    await useProjects.getState().load()
    expect(useProjects.getState().projects).toHaveLength(2)
    expect(useProjects.getState().selectedId).toBe('p1')
  })

  it('selects a newly created project', async () => {
    await useProjects.getState().create('New')
    expect(useProjects.getState().selectedId).toBe('pNew')
    expect(useProjects.getState().projects.at(-1)?.name).toBe('New')
  })
})

describe('useProjects.delete', () => {
  it('removes the project and reselects when the deleted one was selected', async () => {
    vi.spyOn(api, 'deleteProject').mockResolvedValue({ ok: true })
    useProjects.setState({
      projects: [{ id: 'a', name: 'A', role: '' }, { id: 'b', name: 'B', role: '' }],
      selectedId: 'a',
    })
    await useProjects.getState().delete('a')
    const s = useProjects.getState()
    expect(s.projects.map((p) => p.id)).toEqual(['b'])
    expect(s.selectedId).toBe('b')
  })

  it('sets selectedId to null when the last project is deleted', async () => {
    vi.spyOn(api, 'deleteProject').mockResolvedValue({ ok: true })
    useProjects.setState({ projects: [{ id: 'a', name: 'A', role: '' }], selectedId: 'a' })
    await useProjects.getState().delete('a')
    expect(useProjects.getState().projects).toEqual([])
    expect(useProjects.getState().selectedId).toBeNull()
  })
})

describe('useProjects.delete when the server refuses', () => {
  it('keeps the project in the list instead of pretending it is gone', async () => {
    // The server refuses (409) while an autopilot shift is starting, and `apiFetch` does not throw
    // on a non-2xx — so a caller that ignores the result removes a project that still exists and
    // watches it reappear on the next reload.
    vi.spyOn(api, 'deleteProject').mockResolvedValue({ ok: false, error: 'shift starting' })
    useProjects.setState({ projects: [{ id: 'a', name: 'A', role: '' }], selectedId: 'a' })
    await expect(useProjects.getState().delete('a')).rejects.toThrow('shift starting')
    expect(useProjects.getState().projects.map((p) => p.id)).toEqual(['a'])
    expect(useProjects.getState().selectedId).toBe('a')
  })
})
