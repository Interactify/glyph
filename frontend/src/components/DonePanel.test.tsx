import { describe, it, expect, vi, beforeEach } from 'vitest'
import { render, screen, fireEvent, waitFor } from '@testing-library/react'
import { DonePanel } from './DonePanel'
import { api, NO_PROJECT_ID, type OpenChat } from '../lib/api'
import { useToasts } from '../store/toasts'

vi.mock('../lib/api', async (orig) => {
  const real = await orig<typeof import('../lib/api')>()
  return { ...real, api: { ...real.api, getDoneChats: vi.fn(), setDone: vi.fn() } }
})

const chat = (id: string, over: Partial<OpenChat> = {}): OpenChat =>
  ({ id, project_id: 'p1', project_name: 'Alpha Beta', project_hidden: 0, title: `Chat ${id}`,
     done_at: '2026-11-24 10:00:00', ...over }) as OpenChat

beforeEach(() => {
  vi.mocked(api.getDoneChats).mockReset()
  vi.mocked(api.setDone).mockReset()
})

describe('DonePanel', () => {
  it('lists done chats newest first with project and when they were marked done', async () => {
    vi.mocked(api.getDoneChats).mockResolvedValue([
      chat('a', { done_at: '2026-11-24 10:00:00' }),
      chat('b', { project_id: NO_PROJECT_ID, project_name: '', done_at: '2026-11-23 09:00:00' }),
    ])
    render(<DonePanel onOpen={vi.fn()} />)
    const rows = await screen.findAllByRole('listitem')
    expect(rows[0]).toHaveTextContent('Chat a')
    expect(rows[1]).toHaveTextContent('Chat b')
    expect(rows[0]).toHaveTextContent('AB')
    expect(rows[1]).toHaveTextContent('No project')
    expect(rows[0].querySelector('time')?.getAttribute('datetime')).toBe('2026-11-24T10:00:00Z')
    expect(api.getDoneChats).toHaveBeenCalledWith(50, 0)
  })

  it('Reopen calls api.setDone(id, false) and removes the row from this view', async () => {
    vi.mocked(api.getDoneChats).mockResolvedValue([chat('a'), chat('b')])
    vi.mocked(api.setDone).mockResolvedValue({ ok: true })
    render(<DonePanel onOpen={vi.fn()} />)
    await screen.findByText('Chat a')
    fireEvent.click(screen.getAllByRole('button', { name: /reopen/i })[0])
    await waitFor(() => expect(screen.queryByText('Chat a')).toBeNull())
    expect(api.setDone).toHaveBeenCalledWith('a', false)
    expect(screen.getByText('Chat b')).toBeTruthy()
  })

  it('keeps the row and toasts when reopening fails', async () => {
    vi.mocked(api.getDoneChats).mockResolvedValue([chat('a')])
    vi.mocked(api.setDone).mockResolvedValue({ ok: false, error: 'Stop it first' })
    const push = vi.spyOn(useToasts.getState(), 'push')
    render(<DonePanel onOpen={vi.fn()} />)
    await screen.findByText('Chat a')
    fireEvent.click(screen.getByRole('button', { name: /reopen/i }))
    await waitFor(() => expect(push).toHaveBeenCalledWith('Stop it first', 'error'))
    expect(screen.getByText('Chat a')).toBeTruthy()
  })

  it('clicking a chat opens it to read without reopening it', async () => {
    vi.mocked(api.getDoneChats).mockResolvedValue([chat('a')])
    const onOpen = vi.fn()
    render(<DonePanel onOpen={onOpen} />)
    fireEvent.click(await screen.findByText('Chat a'))
    expect(onOpen).toHaveBeenCalledWith('p1', 'a')
    expect(api.setDone).not.toHaveBeenCalled()
  })

  it('"Show more" loads the next page with offset 50', async () => {
    const page = Array.from({ length: 50 }, (_, i) => chat(`c${i}`))
    vi.mocked(api.getDoneChats).mockResolvedValueOnce(page).mockResolvedValueOnce([chat('last')])
    render(<DonePanel onOpen={vi.fn()} />)
    fireEvent.click(await screen.findByRole('button', { name: /show more/i }))
    await screen.findByText('Chat last')
    expect(api.getDoneChats).toHaveBeenLastCalledWith(50, 50)
    expect(screen.queryByRole('button', { name: /show more/i })).toBeNull()
  })

  it('empty state says there are no done chats', async () => {
    vi.mocked(api.getDoneChats).mockResolvedValue([])
    render(<DonePanel onOpen={vi.fn()} />)
    expect(await screen.findByText(/no done chats/i)).toBeTruthy()
  })

  it('a failed first load shows retry, not the empty state', async () => {
    vi.mocked(api.getDoneChats).mockRejectedValueOnce(new Error('down')).mockResolvedValueOnce([chat('a')])
    render(<DonePanel onOpen={vi.fn()} />)
    expect(await screen.findByText(/could not load done chats/i)).toBeTruthy()
    expect(screen.queryByText(/no done chats/i)).toBeNull()
    fireEvent.click(screen.getByRole('button', { name: /retry/i }))
    expect(await screen.findByText('Chat a')).toBeTruthy()
    expect(screen.queryByText(/could not load/i)).toBeNull()
  })

  it('a Reopen that rejects toasts and keeps the row', async () => {
    vi.mocked(api.getDoneChats).mockResolvedValue([chat('a')])
    vi.mocked(api.setDone).mockRejectedValue(new Error('network'))
    const push = vi.spyOn(useToasts.getState(), 'push')
    render(<DonePanel onOpen={vi.fn()} />)
    await screen.findByText('Chat a')
    fireEvent.click(screen.getByRole('button', { name: /reopen/i }))
    await waitFor(() => expect(push).toHaveBeenCalledWith('Could not reopen the chat', 'error'))
    expect(screen.getByText('Chat a')).toBeTruthy()
  })

  it('after a Reopen, Show more asks with offset 49', async () => {
    const page = Array.from({ length: 50 }, (_, i) => chat(`c${i}`))
    vi.mocked(api.getDoneChats).mockResolvedValueOnce(page).mockResolvedValueOnce([chat('c49'), chat('last')])
    vi.mocked(api.setDone).mockResolvedValue({ ok: true })
    render(<DonePanel onOpen={vi.fn()} />)
    await screen.findByText('Chat c0')
    fireEvent.click(screen.getAllByRole('button', { name: /reopen/i })[0])
    await waitFor(() => expect(screen.queryByText('Chat c0')).toBeNull())
    fireEvent.click(screen.getByRole('button', { name: /show more/i }))
    await screen.findByText('Chat last')
    expect(api.getDoneChats).toHaveBeenLastCalledWith(50, 49)
    expect(screen.getAllByText('Chat c49')).toHaveLength(1)
  })
})
