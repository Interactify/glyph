import { describe, it, expect, beforeEach, vi } from 'vitest'

vi.mock('../lib/api', () => ({ api: { resolveBlockedTask: vi.fn(async () => {}) } }))

import { useBlocked } from './blocked'
import { api } from '../lib/api'

beforeEach(() => useBlocked.setState({ pending: [] }))

describe('blocked store', () => {
  it('adds and resolves pending blocked tasks', async () => {
    useBlocked.getState().add({ id: 'b1', task_id: 't1', title: 'Fix tests', feedback: 'tests fail' })
    expect(useBlocked.getState().pending).toHaveLength(1)

    await useBlocked.getState().resolve('b1', 'retry', 'fixed now')
    expect(useBlocked.getState().pending).toHaveLength(0)
    expect(api.resolveBlockedTask).toHaveBeenCalledWith('b1', 'retry', 'fixed now')
  })
})

describe('decision cards across rounds', () => {
  it('the same task blocked again keeps one card', () => {
    // The engine shows a task's card again under the id it already has when the next round revives it.
    const card = { id: 'b1', task_id: 'b', title: 'Task b', feedback: 'first' }
    useBlocked.getState().add(card)
    useBlocked.getState().add({ ...card, feedback: 'second' })
    expect(useBlocked.getState().pending).toEqual([{ ...card, feedback: 'second' }])
  })

  it('a card is withdrawn when its task got there on its own', () => {
    useBlocked.getState().add({ id: 'b1', task_id: 'b', title: 'Task b', feedback: '' })
    useBlocked.getState().add({ id: 'c1', task_id: 'c', title: 'Task c', feedback: '' })
    useBlocked.getState().withdraw('b1')
    expect(useBlocked.getState().pending.map((p) => p.id)).toEqual(['c1'])
  })
})

describe('a refused answer', () => {
  it('says why, and does not bring back a card the server no longer holds', async () => {
    const { useToasts } = await import('./toasts')
    useToasts.setState({ toasts: [] })
    vi.mocked(api.resolveBlockedTask).mockResolvedValueOnce({
      ok: false, error: 'that decision card is no longer known — use Reset on the task',
    })
    useBlocked.getState().add({ id: 'b1', task_id: 'b', title: 'Task b', feedback: '' })
    await useBlocked.getState().resolve('b1', 'retry')
    expect(useBlocked.getState().pending).toEqual([])
    expect(useToasts.getState().toasts.map((t) => [t.type, t.text])).toEqual([
      ['error', 'that decision card is no longer known — use Reset on the task'],
    ])
  })

  it('keeps the question of a task that is running right now', async () => {
    const { useToasts } = await import('./toasts')
    useToasts.setState({ toasts: [] })
    vi.mocked(api.resolveBlockedTask).mockResolvedValueOnce({
      ok: false, error: 'that task is running right now — stop the run first', kept: true,
    })
    const card = { id: 'b1', task_id: 'b', title: 'Task b', feedback: '' }
    useBlocked.getState().add(card)
    await useBlocked.getState().resolve('b1', 'skip')
    expect(useBlocked.getState().pending).toEqual([card])
    expect(useToasts.getState().toasts).toHaveLength(1)
  })
})

describe('reading the cards back from the server', () => {
  it('replaces what is on screen with what the server still asks about', async () => {
    const { api: realApi } = await import('../lib/api')
    ;(realApi as any).getPending = vi.fn(async () => ({
      pending: [
        { type: 'clarify_requested', id: 'c1' },
        { type: 'blocked_task', id: 'b2', task_id: 'y', title: 'Task y', feedback: 'why' },
      ],
    }))
    useBlocked.getState().add({ id: 'b1', task_id: 'x', title: 'Task x', feedback: '' })
    await useBlocked.getState().sync('sess-1')
    expect(useBlocked.getState().pending).toEqual([
      { id: 'b2', task_id: 'y', title: 'Task y', feedback: 'why', session_id: 'sess-1' },
    ])
  })

  it('does not write another session\'s cards onto this screen', async () => {
    const { api: realApi } = await import('../lib/api')
    ;(realApi as any).getPending = vi.fn(async () => ({
      pending: [{ type: 'blocked_task', id: 'b2', task_id: 'y', title: 'Task y', feedback: '' }],
    }))
    const card = { id: 'b1', task_id: 'x', title: 'Task x', feedback: '' }
    useBlocked.getState().add(card)
    await useBlocked.getState().sync('sess-1', () => false)
    expect(useBlocked.getState().pending).toEqual([card])
  })

  it('keeps the cards when the read fails', async () => {
    const { api: realApi } = await import('../lib/api')
    ;(realApi as any).getPending = vi.fn(async () => { throw new Error('offline') })
    const card = { id: 'b1', task_id: 'x', title: 'Task x', feedback: '' }
    useBlocked.getState().add(card)
    await useBlocked.getState().sync('sess-1')
    expect(useBlocked.getState().pending).toEqual([card])
  })
})

describe('cards belong to a session', () => {
  it('does not restore a refused card onto another session\'s screen', async () => {
    const { useSessions } = await import('./sessions')
    const { useToasts } = await import('./toasts')
    useSessions.setState({ selectedId: 'sess-2' } as any)
    useToasts.setState({ toasts: [] })
    vi.mocked(api.resolveBlockedTask).mockResolvedValueOnce({
      ok: false, error: 'it could not be broken down — nothing was split out', kept: true,
    })
    useBlocked.getState().add({ id: 'b1', task_id: 'a', title: 'Task a', feedback: '', session_id: 'sess-1' })
    await useBlocked.getState().resolve('b1', 'decompose')
    expect(useBlocked.getState().pending).toEqual([])
    expect(useToasts.getState().toasts).toHaveLength(1)     // the person who pressed it is still told

    // ...and it does come back on its own session's screen
    useSessions.setState({ selectedId: 'sess-1' } as any)
    vi.mocked(api.resolveBlockedTask).mockResolvedValueOnce({ ok: false, error: 'nope', kept: true })
    const card = { id: 'b2', task_id: 'a', title: 'Task a', feedback: '', session_id: 'sess-1' }
    useBlocked.getState().add(card)
    await useBlocked.getState().resolve('b2', 'decompose')
    expect(useBlocked.getState().pending).toEqual([card])
  })
})

describe('a card that arrives late', () => {
  it('is dropped when it belongs to a session that is no longer on screen', async () => {
    const { useSessions } = await import('./sessions')
    useSessions.setState({ selectedId: 'sess-2' } as any)
    useBlocked.getState().add({ id: 'b-old', task_id: 'a', title: 'Task a', feedback: 'from sess-1', session_id: 'sess-1' })
    expect(useBlocked.getState().pending).toEqual([])
    useBlocked.getState().add({ id: 'b-new', task_id: 'a', title: 'Task a', feedback: 'here', session_id: 'sess-2' })
    expect(useBlocked.getState().pending.map((p) => p.id)).toEqual(['b-new'])
    // an older payload with no session on it is still shown
    useBlocked.getState().add({ id: 'b-plain', task_id: 'z', title: 'Task z', feedback: '' })
    expect(useBlocked.getState().pending.map((p) => p.id)).toEqual(['b-new', 'b-plain'])
  })
})

describe('a read that lands after the run moved on', () => {
  it('does not bring back a card withdrawn while it was in flight', async () => {
    const { useSessions } = await import('./sessions')
    useSessions.setState({ selectedId: 'sess-1' } as any)
    useBlocked.setState({ pending: [], gone: {} })
    useBlocked.getState().add({ id: 'bk1', task_id: 'b', title: 'Task b', feedback: '', session_id: 'sess-1' })
    const at = useBlocked.getState().mark()
    useBlocked.getState().withdraw('bk1')                  // the run took the task back mid-read
    useBlocked.getState().apply('sess-1', [{ type: 'blocked_task', id: 'bk1', task_id: 'b', title: 'Task b', feedback: '' }], at)
    expect(useBlocked.getState().pending).toEqual([])
  })

  it('shows a card the task raised again after it was withdrawn', async () => {
    const { useSessions } = await import('./sessions')
    useSessions.setState({ selectedId: 'sess-1' } as any)
    useBlocked.setState({ pending: [], gone: {} })
    const at = useBlocked.getState().mark()                // a read starts...
    useBlocked.getState().withdraw('bk1')                  // ...the run takes the task back...
    // ...and it blocks again under the same card id: the live event is the newest word
    useBlocked.getState().add({ id: 'bk1', task_id: 'b', title: 'Task b', feedback: 'again', session_id: 'sess-1' })
    expect(useBlocked.getState().pending.map((p) => p.id)).toEqual(['bk1'])
    useBlocked.getState().apply('sess-1', [{ type: 'blocked_task', id: 'bk1', task_id: 'b', title: 'Task b', feedback: 'again' }], at)
    expect(useBlocked.getState().pending.map((p) => p.id)).toEqual(['bk1'])
  })
})

describe('a read that lands after a card was raised', () => {
  it('does not wipe a card the run put up while it was in flight', async () => {
    const { useSessions } = await import('./sessions')
    useSessions.setState({ selectedId: 'sess-1' } as any)
    useBlocked.setState({ pending: [], gone: {}, seen: {} })
    const at = useBlocked.getState().mark()               // a read starts...
    useBlocked.getState().add({ id: 'live', task_id: 'c', title: 'Task c', feedback: 'new', session_id: 'sess-1' })
    useBlocked.getState().apply('sess-1', [{ type: 'blocked_task', id: 'old', task_id: 'b', title: 'Task b', feedback: '' }], at)
    expect(useBlocked.getState().pending.map((p) => p.id).sort()).toEqual(['live', 'old'])
  })

  it('does not put back a card the person just answered', async () => {
    const { useSessions } = await import('./sessions')
    useSessions.setState({ selectedId: 'sess-1' } as any)
    useBlocked.setState({ pending: [], gone: {}, seen: {} })
    useBlocked.getState().add({ id: 'bk1', task_id: 'b', title: 'Task b', feedback: '', session_id: 'sess-1' })
    const at = useBlocked.getState().mark()
    vi.mocked(api.resolveBlockedTask).mockResolvedValueOnce({ ok: true })
    await useBlocked.getState().resolve('bk1', 'skip')
    useBlocked.getState().apply('sess-1', [{ type: 'blocked_task', id: 'bk1', task_id: 'b', title: 'Task b', feedback: '' }], at)
    expect(useBlocked.getState().pending).toEqual([])
  })

  it('keeps knowing what stopped standing across a session change', async () => {
    const { useSessions } = await import('./sessions')
    useSessions.setState({ selectedId: 'sess-1' } as any)
    useBlocked.setState({ pending: [], gone: {}, seen: {} })
    useBlocked.getState().add({ id: 'bk1', task_id: 'b', title: 'Task b', feedback: '', session_id: 'sess-1' })
    const at = useBlocked.getState().mark()
    useBlocked.getState().withdraw('bk1')
    useBlocked.getState().clear()                          // the person switched session and back
    useBlocked.getState().apply('sess-1', [{ type: 'blocked_task', id: 'bk1', task_id: 'b', title: 'Task b', feedback: '' }], at)
    expect(useBlocked.getState().pending).toEqual([])
  })
})

describe('two reads in flight', () => {
  it('lets the newer one speak, whichever lands last', async () => {
    const { useSessions } = await import('./sessions')
    useSessions.setState({ selectedId: 'sess-1' } as any)
    useBlocked.setState({ pending: [], gone: {}, seen: {}, applied: 0 })
    const card = { type: 'blocked_task', id: 'bk1', task_id: 'b', title: 'Task b', feedback: '' }
    const older = useBlocked.getState().mark()            // a read starts…
    const newer = useBlocked.getState().mark()            // …and a second one after it
    useBlocked.getState().withdraw('bk1')                 // the run takes the task back
    useBlocked.getState().apply('sess-1', [], newer)      // the newer read: it is gone
    useBlocked.getState().apply('sess-1', [card], older)  // the older one lands last
    expect(useBlocked.getState().pending).toEqual([])
  })

  it('does not let an older read swallow a card a newer one brought', async () => {
    const { useSessions } = await import('./sessions')
    useSessions.setState({ selectedId: 'sess-1' } as any)
    useBlocked.setState({ pending: [], gone: {}, seen: {}, applied: 0 })
    // the card was raised while the socket was down: it can only come from a read, so it has no
    // live stamp of its own
    const older = useBlocked.getState().mark()
    const newer = useBlocked.getState().mark()
    useBlocked.getState().apply('sess-1', [{ type: 'blocked_task', id: 'bk1', task_id: 'b', title: 'Task b', feedback: '' }], newer)
    useBlocked.getState().apply('sess-1', [], older)
    expect(useBlocked.getState().pending.map((p) => p.id)).toEqual(['bk1'])
  })
})
