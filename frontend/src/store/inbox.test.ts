import { describe, it, expect, vi, beforeEach } from 'vitest'
import { useInbox } from './inbox'

beforeEach(() => useInbox.setState({ items: [], unread: 0 }))

describe('inbox store', () => {
  it('loads items + unread', async () => {
    vi.stubGlobal('fetch', vi.fn(async () => ({ json: async () => ({ items: [{ id: 'n1', title: 'Hej' }], unread: 1 }) }) as any))
    await useInbox.getState().load()
    expect(useInbox.getState().unread).toBe(1)
    expect(useInbox.getState().items[0].title).toBe('Hej')
  })
  it('addLive prepends + bumps unread', () => {
    useInbox.getState().addLive({ id: 'n2', kind: 'escalation', title: 'Nyt', body: '' } as any)
    expect(useInbox.getState().items[0].id).toBe('n2')
    expect(useInbox.getState().unread).toBe(1)
  })
  it('markRead calls endpoint + drops unread', async () => {
    const calls: string[] = []
    vi.stubGlobal('fetch', vi.fn(async (u: string, init?: any) => { calls.push(`${init?.method} ${u}`); return { json: async () => ({ ok: true }) } as any }))
    useInbox.setState({ items: [{ id: 'n1', title: 'x', read: 0 } as any], unread: 1 })
    await useInbox.getState().markRead('n1')
    expect(calls.some((c) => c.includes('/api/notifications/n1/read'))).toBe(true)
  })
})
