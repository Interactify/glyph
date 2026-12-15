import { describe, it, expect, beforeEach, vi } from 'vitest'

vi.mock('../lib/api', () => ({
  NO_PROJECT_ID: 'no-project',
  api: new Proxy({
    getOpenChats: vi.fn(async () => []),
    setDone: vi.fn(async () => ({ ok: true })),
    setPinned: vi.fn(async () => {}),
    renameSession: vi.fn(async () => {}),
  } as Record<string, unknown>, {
    // Everything else serverEvents may re-read answers with an empty list.
    get: (t, name: string) => (name in t ? t[name] : () => Promise.resolve([])),
  }),
}))

import { useOpenChats } from './openChats'
import { useSessions } from './sessions'
import { useToasts } from './toasts'
import { api } from '../lib/api'
import type { OpenChat } from '../lib/api'
import { applyServerEvents } from '../lib/serverEvents'
import type { ServerEvent } from '../lib/events'

const chat = (id: string, o: Partial<OpenChat> = {}): OpenChat => ({
  id, project_id: 'p1', title: id, status: 'idle', pinned: 0,
  project_name: 'P1', project_hidden: 0, updated_at: '2026-01-01T00:00:00', ...o,
} as OpenChat)

beforeEach(() => {
  useOpenChats.setState({ chats: [], loaded: false })
  useToasts.setState({ toasts: [] })
  vi.clearAllMocks()
})

describe('open chats store', () => {
  it('load fills chats from api.getOpenChats in server order', async () => {
    vi.mocked(api.getOpenChats).mockResolvedValueOnce([chat('b'), chat('a')])
    await useOpenChats.getState().load()
    expect(useOpenChats.getState().chats.map((c) => c.id)).toEqual(['b', 'a'])
    expect(useOpenChats.getState().loaded).toBe(true)
  })

  it('an open_chat_added during load survives the load', async () => {
    let resolve!: (v: OpenChat[]) => void
    vi.mocked(api.getOpenChats).mockReturnValueOnce(new Promise((r) => { resolve = r }))
    const p = useOpenChats.getState().load()
    applyServerEvents([{ type: 'open_chat_added', chat: chat('new') } as ServerEvent])
    resolve([chat('old')])
    await p
    expect(useOpenChats.getState().chats.map((c) => c.id).sort()).toEqual(['new', 'old'])
  })

  it('an open_chat_removed during load is not undone by the load', async () => {
    let resolve!: (v: OpenChat[]) => void
    vi.mocked(api.getOpenChats).mockReturnValueOnce(new Promise((r) => { resolve = r }))
    const p = useOpenChats.getState().load()
    applyServerEvents([{ type: 'open_chat_removed', session_id: 'gone' } as ServerEvent])
    resolve([chat('gone'), chat('kept')])
    await p
    expect(useOpenChats.getState().chats.map((c) => c.id)).toEqual(['kept'])
  })

  it('markDone toasts and returns ok:false when the request fails', async () => {
    useOpenChats.getState().add(chat('a'))
    vi.mocked(api.setDone).mockRejectedValueOnce(new Error('Failed to fetch'))
    const res = await useOpenChats.getState().markDone('a')
    expect(res.ok).toBe(false)
    expect(useOpenChats.getState().chats).toHaveLength(1)
    expect(useToasts.getState().toasts[0]).toMatchObject({ type: 'error' })
  })

  it('add replaces an existing id instead of duplicating it', () => {
    useOpenChats.getState().add(chat('a', { title: 'old' }))
    useOpenChats.getState().add(chat('a', { title: 'new' }))
    const cs = useOpenChats.getState().chats
    expect(cs).toHaveLength(1)
    expect(cs[0].title).toBe('new')
  })

  it('pinned chats sort above unpinned', () => {
    const s = useOpenChats.getState()
    s.add(chat('a', { updated_at: '2026-01-03T00:00:00' }))
    s.add(chat('b', { pinned: 1, updated_at: '2026-01-01T00:00:00' }))
    s.add(chat('c', { updated_at: '2026-01-02T00:00:00' }))
    expect(useOpenChats.getState().chats.map((c) => c.id)).toEqual(['b', 'a', 'c'])
  })

  it('open_chat_removed removes the row', () => {
    useOpenChats.getState().add(chat('a'))
    applyServerEvents([{ type: 'open_chat_removed', session_id: 'a' } as ServerEvent])
    expect(useOpenChats.getState().chats).toHaveLength(0)
  })

  it('open_chat_added adds the row through the handler', () => {
    applyServerEvents([{ type: 'open_chat_added', chat: chat('a') } as ServerEvent])
    expect(useOpenChats.getState().chats.map((c) => c.id)).toEqual(['a'])
  })

  it('session_status from another project patches that row', () => {
    useOpenChats.getState().add(chat('a', { project_id: 'other' }))
    applyServerEvents([{ type: 'session_status', session_id: 'a', status: 'running' } as ServerEvent])
    expect(useOpenChats.getState().chats[0].status).toBe('running')
  })

  // The server stamps updated_at on every status write (db.set_session_status), and orders the
  // list by it: a chat that starts running moves up live, as it would after a reload.
  it('a status change bumps updated_at to now, in the server\'s shape, and re-sorts', () => {
    vi.useFakeTimers()
    vi.setSystemTime(new Date('2026-03-04T05:06:07.890Z'))
    try {
      useOpenChats.setState({ chats: [
        chat('new', { updated_at: '2026-02-01 00:00:00' }),
        chat('old', { updated_at: '2026-01-01 00:00:00' }),
      ] })
      applyServerEvents([{ type: 'session_status', session_id: 'old', status: 'running' } as ServerEvent])
      const chats = useOpenChats.getState().chats
      expect(chats.map((c) => c.id)).toEqual(['old', 'new'])
      expect(chats[0].updated_at).toBe('2026-03-04 05:06:07')
      vi.setSystemTime(new Date('2026-03-04T05:06:09.000Z'))
      applyServerEvents([{ type: 'session_status', session_id: 'new', status: 'queued' } as ServerEvent])
      expect(useOpenChats.getState().chats.map((c) => c.id)).toEqual(['new', 'old'])
    } finally {
      vi.useRealTimers()
    }
  })

  it('a patch without a status leaves updated_at and the order alone', () => {
    useOpenChats.setState({ chats: [
      chat('new', { updated_at: '2026-02-01 00:00:00' }),
      chat('old', { updated_at: '2026-01-01 00:00:00' }),
    ] })
    useOpenChats.getState().patch('old', { title: 'renamed' })
    expect(useOpenChats.getState().chats.map((c) => [c.id, c.updated_at]))
      .toEqual([['new', '2026-02-01 00:00:00'], ['old', '2026-01-01 00:00:00']])
  })

  it('dropProject removes every row of that project', () => {
    const s = useOpenChats.getState()
    s.add(chat('a', { project_id: 'p1' }))
    s.add(chat('b', { project_id: 'p2' }))
    s.add(chat('c', { project_id: 'p1' }))
    useOpenChats.getState().dropProject('p1')
    expect(useOpenChats.getState().chats.map((c) => c.id)).toEqual(['b'])
  })

  it('markDone keeps the row and toasts the server error on 409', async () => {
    useOpenChats.getState().add(chat('a'))
    vi.mocked(api.setDone).mockResolvedValueOnce({ ok: false, error: 'Stop it first' })
    const res = await useOpenChats.getState().markDone('a')
    expect(res).toEqual({ ok: false, error: 'Stop it first' })
    expect(useOpenChats.getState().chats).toHaveLength(1)
    const t = useToasts.getState().toasts
    expect(t[0]).toMatchObject({ text: 'Stop it first', type: 'error' })
  })

  it('markDone removes the row on success', async () => {
    useOpenChats.getState().add(chat('a'))
    await useOpenChats.getState().markDone('a')
    expect(useOpenChats.getState().chats).toHaveLength(0)
  })

  it('togglePin calls the api, patches and re-sorts', async () => {
    const s = useOpenChats.getState()
    s.add(chat('a', { updated_at: '2026-01-03T00:00:00' }))
    s.add(chat('b', { updated_at: '2026-01-01T00:00:00' }))
    await useOpenChats.getState().togglePin('b')
    expect(api.setPinned).toHaveBeenCalledWith('b', true)
    expect(useOpenChats.getState().chats.map((c) => c.id)).toEqual(['b', 'a'])
  })

  it('togglePin pins the session in useSessions too, when it is listed there', async () => {
    useSessions.setState({ sessions: [{ ...chat('x') }, { ...chat('b') }] as never })
    useOpenChats.getState().add(chat('b'))
    await useOpenChats.getState().togglePin('b')
    expect(useSessions.getState().sessions.map((x) => [x.id, x.pinned])).toEqual([['b', 1], ['x', 0]])
  })

  it('rename calls renameSession and patches the title', async () => {
    useOpenChats.getState().add(chat('a'))
    await useOpenChats.getState().rename('a', 'Hello')
    expect(api.renameSession).toHaveBeenCalledWith('a', 'Hello')
    expect(useOpenChats.getState().chats[0].title).toBe('Hello')
  })
})
