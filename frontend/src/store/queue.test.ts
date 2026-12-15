import { describe, it, expect, vi, beforeEach } from 'vitest'
import { useQueue } from './queue'

beforeEach(() => useQueue.setState({ items: [], paused: true }))

describe('queue store', () => {
  it('loads paused + items', async () => {
    vi.stubGlobal('fetch', vi.fn(async () => ({ json: async () => ({ paused: false, items: [{ session_id: 'a' }] }) }) as any))
    await useQueue.getState().load()
    expect(useQueue.getState().paused).toBe(false)
    expect(useQueue.getState().items.length).toBe(1)
  })

  it('move calls the endpoint', async () => {
    const calls: string[] = []
    vi.stubGlobal('fetch', vi.fn(async (u: string, init?: any) => { calls.push(`${init?.method} ${u}`); return { json: async () => ({ ok: true }) } as any }))
    await useQueue.getState().move('a', 'up')
    expect(calls.some((c) => c.includes('/api/queue/move'))).toBe(true)
  })

  it('remove calls the endpoint', async () => {
    const calls: string[] = []
    vi.stubGlobal('fetch', vi.fn(async (u: string, init?: any) => { calls.push(`${init?.method} ${u}`); return { json: async () => ({ ok: true }) } as any }))
    await useQueue.getState().remove('a')
    expect(calls.some((c) => c.includes('/api/queue/remove'))).toBe(true)
  })

  it('remove names the one item when the row has an id', async () => {
    // A session can be queued more than once (a chat, then its plan); ✕ on one row removes that row.
    const bodies: any[] = []
    vi.stubGlobal('fetch', vi.fn(async (_u: string, init?: any) => { bodies.push(JSON.parse(init?.body ?? '{}')); return { json: async () => ({ ok: true }) } as any }))
    await useQueue.getState().remove('a', 7)
    expect(bodies[0]).toEqual({ session_id: 'a', item_id: 7 })
  })

  it('setState updates from a live event', () => {
    useQueue.getState().setState(true, [{ session_id: 'x' } as any])
    expect(useQueue.getState().paused).toBe(true)
    expect(useQueue.getState().items[0].session_id).toBe('x')
  })
})

describe('queue store — the armed pause comes off the wire', () => {
  it('reads pause_after_task from the server, not from a local guess', async () => {
    // Renaming this key on either side left BOTH suites green: every other test set the store's
    // field directly instead of reading what the server actually sends.
    vi.stubGlobal('fetch', vi.fn(async () => ({
      json: async () => ({ paused: false, items: [], pause_after_task: ['sess-9'] }),
    }) as any))
    await useQueue.getState().load()
    expect(useQueue.getState().pauseAfterTask).toEqual(['sess-9'])
  })

  it('a broadcast that omits the field leaves the armed state alone', () => {
    // Older/partial queue_state payloads must not silently disarm the UI's view of a live request.
    useQueue.setState({ items: [], paused: false, pauseAfterTask: ['sess-9'] })
    useQueue.getState().setState(false, [])
    expect(useQueue.getState().pauseAfterTask).toEqual(['sess-9'])
    useQueue.getState().setState(false, [], [])
    expect(useQueue.getState().pauseAfterTask).toEqual([])
  })
})
