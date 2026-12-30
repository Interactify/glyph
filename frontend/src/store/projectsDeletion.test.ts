import { act } from '@testing-library/react'
import { beforeEach, describe, expect, it, vi } from 'vitest'

vi.mock('../lib/api', () => ({
  NO_PROJECT_ID: 'no-project',
  api: {
    getProjects: vi.fn(),
    deleteProject: vi.fn(),
  },
}))

import { api } from '../lib/api'
import { askDeleteProject, useProjects } from './projects'
import { useConfirm } from './confirm'
import { useOpenChats } from './openChats'
import { useOverview } from './overview'
import { useSessions } from './sessions'

const project = (id: string, name = id) => ({ id, name, role: '' })
const overviewProject = (id: string) => ({ id, name: id, running: [], queued: 0 })
const chat = (id: string, projectId: string) => ({
  id, project_id: projectId, title: id, status: 'idle', pinned: 0, project_name: projectId, project_hidden: 0,
})
const session = (id: string, projectId: string) => ({
  id, project_id: projectId, title: id, status: 'idle', pinned: 0,
})

beforeEach(() => {
  vi.clearAllMocks()
  useProjects.setState({ projects: [], selectedId: null } as never)
  useOverview.setState({ projects: [], paused: false } as never)
  useOpenChats.setState({ chats: [], loaded: true } as never)
  useSessions.setState({ sessions: [], selectedId: null, renaming: null } as never)
  useConfirm.setState({ open: false, opts: null, resolve: null, checked: false } as never)
})

async function confirmDeletion(deletion: Promise<void>) {
  await vi.waitFor(() => expect(useConfirm.getState().open).toBe(true))
  await act(async () => {
    useConfirm.getState().respond(true)
    await deletion
  })
}

describe('safe project deletion across stores', () => {
  it('keeps the checkout in the confirmation and synchronizes every visible project/session list', async () => {
    useProjects.setState({ projects: [project('p1', 'Alpha'), project('p2', 'Beta')], selectedId: 'p1' })
    useOverview.setState({ projects: [overviewProject('p1'), overviewProject('p2'), overviewProject('no-project')], paused: false })
    useOpenChats.setState({ chats: [chat('s1', 'p1'), chat('s2', 'p2')], loaded: true })
    useSessions.setState({ sessions: [session('s1', 'p1'), session('s2', 'p2')], selectedId: 's1', renaming: 's1' })
    vi.mocked(api.deleteProject).mockResolvedValue({ ok: true })

    const deletion = askDeleteProject('p1')
    await vi.waitFor(() => expect(useConfirm.getState().open).toBe(true))
    expect(useConfirm.getState().opts?.body).toContain('source folder/checkout is kept')
    expect(useConfirm.getState().opts?.body).toContain('Only Glyph project data and knowledge are permanently removed')
    await act(async () => {
      useConfirm.getState().respond(true)
      await deletion
    })

    expect(useProjects.getState().projects.map((p) => p.id)).toEqual(['p2'])
    expect(useProjects.getState().selectedId).toBe('p2')
    expect(useOverview.getState().projects.map((p) => p.id)).toEqual(['p2', 'no-project'])
    expect(useOpenChats.getState().chats.map((c) => c.id)).toEqual(['s2'])
    expect(useSessions.getState().sessions.map((s) => s.id)).toEqual(['s2'])
    expect(useSessions.getState().selectedId).toBe('s2')
    expect(useSessions.getState().renaming).toBeNull()
  })

  it('deletes from Overview when the projects store does not contain the project', async () => {
    useOverview.setState({ projects: [overviewProject('p1'), overviewProject('p2')], paused: false })
    vi.mocked(api.deleteProject).mockResolvedValue({ ok: true })

    await confirmDeletion(askDeleteProject('p1'))

    expect(api.deleteProject).toHaveBeenCalledWith('p1')
    expect(api.getProjects).not.toHaveBeenCalled()
    expect(useOverview.getState().projects.map((p) => p.id)).toEqual(['p2'])
    expect(useProjects.getState().selectedId).toBe('p2')
  })

  it('fetches project data when neither store knows it', async () => {
    vi.mocked(api.getProjects).mockResolvedValue([project('p1', 'Alpha')])
    vi.mocked(api.deleteProject).mockResolvedValue({ ok: true })

    await confirmDeletion(askDeleteProject('p1'))

    expect(api.getProjects).toHaveBeenCalledOnce()
    expect(useConfirm.getState().opts).toBeNull()
    expect(api.deleteProject).toHaveBeenCalledWith('p1')
  })

  it('reports a server refusal without removing any local project or session data', async () => {
    useProjects.setState({ projects: [project('p1'), project('p2')], selectedId: 'p1' })
    useOverview.setState({ projects: [overviewProject('p1'), overviewProject('p2')], paused: false })
    useOpenChats.setState({ chats: [chat('s1', 'p1')], loaded: true })
    useSessions.setState({ sessions: [session('s1', 'p1')], selectedId: 's1', renaming: null })
    vi.mocked(api.deleteProject).mockResolvedValue({ ok: false, error: 'shift starting' })

    const deletion = askDeleteProject('p1')
    await vi.waitFor(() => expect(useConfirm.getState().open).toBe(true))
    await act(async () => {
      useConfirm.getState().respond(true)
      await expect(deletion).rejects.toThrow('shift starting')
    })

    expect(useProjects.getState().projects.map((p) => p.id)).toEqual(['p1', 'p2'])
    expect(useProjects.getState().selectedId).toBe('p1')
    expect(useOverview.getState().projects.map((p) => p.id)).toEqual(['p1', 'p2'])
    expect(useOpenChats.getState().chats.map((c) => c.id)).toEqual(['s1'])
    expect(useSessions.getState().selectedId).toBe('s1')
  })
})
