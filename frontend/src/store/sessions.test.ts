import { describe, it, expect, beforeEach, vi } from 'vitest'

vi.mock('../lib/api', () => ({
  api: { setPinned: vi.fn(async () => {}) },
}))

import { useSessions } from './sessions'
import { useOpenChats } from './openChats'
import type { OpenChat, Session } from '../lib/api'

const sess = (id: string, pinned = 0, status = 'idle'): Session => ({
  id,
  project_id: 'p1',
  title: id,
  status,
  pinned,
})

beforeEach(() => useSessions.setState({ sessions: [], selectedId: null }))

// The sidebar renders the open-chats store; ⌘K, /category and the composer write this one. Each
// write here must reach the row, or the row shows what the chat no longer is.
describe('sessions store mirrors into the open chats', () => {
  const open = (id: string, o: Partial<OpenChat> = {}) =>
    ({ ...sess(id), project_name: 'P1', project_hidden: 0, updated_at: '2026-01-01', ...o }) as OpenChat

  it('togglePin pins the open chat too, and it moves to the top', async () => {
    useOpenChats.setState({ chats: [open('s1', { updated_at: '2026-01-02' }), open('s2')] })
    useSessions.setState({ sessions: [sess('s1'), sess('s2')] })
    await useSessions.getState().togglePin(sess('s2'))
    expect(useOpenChats.getState().chats.map((c) => [c.id, c.pinned])).toEqual([['s2', 1], ['s1', 0]])
  })

  it('setCategory sets the open chat’s category too', () => {
    useOpenChats.setState({ chats: [open('s1')] })
    useSessions.setState({ sessions: [sess('s1')] })
    useSessions.getState().setCategory('s1', 'bugfix')
    expect(useOpenChats.getState().chats[0].category).toBe('bugfix')
  })
})

describe('sessions store', () => {
  it('togglePin moves a session to the top', async () => {
    useSessions.setState({ sessions: [sess('s1'), sess('s2')] })
    await useSessions.getState().togglePin(sess('s2'))
    expect(useSessions.getState().sessions[0].id).toBe('s2')
    expect(useSessions.getState().sessions[0].pinned).toBe(1)
  })

  it('setStatus updates one session', () => {
    useSessions.setState({ sessions: [sess('s1'), sess('s2')] })
    useSessions.getState().setStatus('s2', 'running')
    const s2 = useSessions.getState().sessions.find((x) => x.id === 's2')
    expect(s2?.status).toBe('running')
  })
})
