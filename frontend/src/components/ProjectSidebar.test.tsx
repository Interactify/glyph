import { render, screen, fireEvent, waitFor, act, within } from '@testing-library/react'
import { describe, it, expect, vi, beforeEach } from 'vitest'
import { ProjectSidebar, NAV } from './ProjectSidebar'
import { ProjectBadge } from './ProjectBadge'
import { Icon } from './Icon'
import { useProjects } from '../store/projects'
import { useSessions } from '../store/sessions'
import { useToasts } from '../store/toasts'
import { useParts } from '../store/parts'
import { useOpenChats } from '../store/openChats'
import { useNewChat } from '../store/newChat'
import { useSearch } from '../store/search'
import { useQueue } from '../store/queue'
import { useConfirm } from '../store/confirm'
import { useWaiting } from '../store/needsYou'
import { api, NO_PROJECT_ID, type OpenChat } from '../lib/api'
vi.mock('../lib/api')

const C = (id: string, pid: string, pname: string, extra: Partial<OpenChat> = {}) =>
  ({ id, project_id: pid, project_name: pname, project_hidden: 0, title: `Chat ${id}`, status: 'idle',
     pinned: 0, needs_you: 0, ...extra }) as OpenChat

/** Two projects, p1 selected; the open chats as given; the selected project's sessions as given. */
function seed(chats: OpenChat[], sessions: any[] = [], selectedSession: string | null = null) {
  useProjects.setState({ projects: [{ id: 'p1', name: 'Acme', role: '' } as any,
                                    { id: 'p2', name: 'Tetris', role: '' } as any], selectedId: 'p1' })
  useSessions.setState({ sessions, selectedId: selectedSession, renaming: null })
  useOpenChats.setState({ chats, loaded: true })
}

const row = (title: string) => screen.getByText(title).closest('[data-session-row]') as HTMLElement
const openMenu = (title: string) => fireEvent.click(within(row(title)).getByRole('button', { name: 'Session actions' }))

beforeEach(() => {
  vi.resetAllMocks()
  try { localStorage.removeItem('glyph.sidebar.more') } catch { /* none */ }
  useParts.setState({ selectedId: null } as any)
  useQueue.setState({ items: [], paused: false } as any)
  useNewChat.setState({ isOpen: false, mode: 'pick' })
  useSearch.setState({ query: '', results: [] })
  useWaiting.setState({ bySession: {}, seq: 0, at: {} })
  useConfirm.setState({ open: false, opts: null, resolve: null, checked: false } as any)
  // The sidebar loads the list on mount; these tests seed it instead (the load has its own test).
  useOpenChats.setState({ load: vi.fn(async () => {}) })
})

describe('one list of open chats across projects', () => {
  it('shows open chats from every project with their project names', () => {
    seed([C('a', 'p1', 'Acme'), C('b', 'p2', 'Tetris')])
    render(<ProjectSidebar view="chat" onNavigate={vi.fn()} onOpenSession={vi.fn()} />)
    expect(within(row('Chat a')).getByText('Acme')).toBeTruthy()
    expect(within(row('Chat b')).getByText('Tetris')).toBeTruthy()
  })

  it('loads the open chats once on mount', () => {
    seed([])
    const load = vi.fn(async () => {})
    useOpenChats.setState({ load } as any)
    const r = render(<ProjectSidebar view="chat" onNavigate={vi.fn()} onOpenSession={vi.fn()} />)
    r.rerender(<ProjectSidebar view="inbox" onNavigate={vi.fn()} onOpenSession={vi.fn()} />)
    expect(load).toHaveBeenCalledTimes(1)
  })

  it('has no project switcher', () => {
    seed([C('a', 'p1', 'Acme')])
    render(<ProjectSidebar view="chat" onNavigate={vi.fn()} onOpenSession={vi.fn()} />)
    expect(screen.queryByLabelText('Switch project')).toBeNull()
    expect(screen.queryByText('Project')).toBeNull()
    expect(screen.queryByText('Sessions')).toBeNull()
    expect(screen.queryByRole('button', { name: 'New project' })).toBeNull()
  })

  it('the search field filters by title and project name; Enter opens the Search view with the query', async () => {
    seed([C('a', 'p1', 'Acme'), C('b', 'p2', 'Tetris', { title: 'Fix the score' })])
    ;(api.search as any).mockResolvedValue([])
    const onNavigate = vi.fn()
    render(<ProjectSidebar view="chat" onNavigate={onNavigate} onOpenSession={vi.fn()} />)
    const field = screen.getByRole('searchbox', { name: 'Search chats' })
    fireEvent.change(field, { target: { value: 'tetris' } })
    expect(screen.queryByText('Chat a')).toBeNull()
    expect(screen.getByText('Fix the score')).toBeTruthy()
    fireEvent.change(field, { target: { value: 'chat a' } })
    expect(screen.getByText('Chat a')).toBeTruthy()
    expect(screen.queryByText('Fix the score')).toBeNull()
    expect(screen.getByRole('button', { name: /Search all chats/ })).toBeTruthy()
    fireEvent.keyDown(field, { key: 'Enter' })
    expect(useSearch.getState().query).toBe('chat a')
    expect(onNavigate).toHaveBeenCalledWith('search')
    await waitFor(() => expect(api.search).toHaveBeenCalledWith('chat a'))
  })

  it('"Search all chats" opens the Search view with the query too', () => {
    seed([C('a', 'p1', 'Acme')])
    ;(api.search as any).mockResolvedValue([])
    const onNavigate = vi.fn()
    render(<ProjectSidebar view="chat" onNavigate={onNavigate} onOpenSession={vi.fn()} />)
    fireEvent.change(screen.getByRole('searchbox', { name: 'Search chats' }), { target: { value: 'nothing here' } })
    fireEvent.click(screen.getByRole('button', { name: /Search all chats/ }))
    expect(useSearch.getState().query).toBe('nothing here')
    expect(onNavigate).toHaveBeenCalledWith('search')
  })

  it('the New chat icon opens the dialog in pick mode; Add project opens it in new-project-only mode', () => {
    seed([C('a', 'p1', 'Acme')])
    render(<ProjectSidebar view="chat" onNavigate={vi.fn()} onOpenSession={vi.fn()} />)
    fireEvent.click(screen.getByRole('button', { name: 'New chat' }))
    expect(useNewChat.getState()).toMatchObject({ isOpen: true, mode: 'pick' })
    act(() => useNewChat.getState().close())
    fireEvent.click(screen.getByRole('button', { name: 'Add project' }))
    expect(useNewChat.getState()).toMatchObject({ isOpen: true, mode: 'new-project-only' })
  })

  it('an empty list says so, and starting one opens the dialog', () => {
    seed([])
    render(<ProjectSidebar view="chat" onNavigate={vi.fn()} onOpenSession={vi.fn()} />)
    fireEvent.click(screen.getByRole('button', { name: /No open chats — start one/ }))
    expect(useNewChat.getState()).toMatchObject({ isOpen: true, mode: 'pick' })
  })

  it('clicking a chat of another project calls onOpenSession(itsProjectId, itsId)', () => {
    seed([C('a', 'p1', 'Acme'), C('b', 'p2', 'Tetris')], [{ id: 'a', title: 'Chat a' }], 'a')
    const onOpenSession = vi.fn()
    const onClose = vi.fn()
    render(<ProjectSidebar view="chat" onNavigate={vi.fn()} onOpenSession={onOpenSession} onClose={onClose} />)
    fireEvent.click(screen.getByText('Chat b'))
    expect(onOpenSession).toHaveBeenCalledWith('p2', 'b')
    expect(onClose).toHaveBeenCalled()
    // the sidebar does not open the session itself: App's openSession is the one way in
    expect(useSessions.getState().selectedId).toBe('a')
  })

  it('a queued run in the queue opens through the same onOpenSession', () => {
    seed([])
    useQueue.setState({ items: [{ session_id: 'q', title: 'Run q', status: 'queued', project_id: 'p2' }] } as any)
    const onOpenSession = vi.fn()
    render(<ProjectSidebar view="chat" onNavigate={vi.fn()} onOpenSession={onOpenSession} />)
    fireEvent.click(screen.getByText('Run q'))
    expect(onOpenSession).toHaveBeenCalledWith('p2', 'q')
  })

  it('the project name/badge opens the project page; a No-project row has no badge and no link', () => {
    seed([C('b', 'p2', 'Tetris'), C('n', NO_PROJECT_ID, 'No project', { project_hidden: 1 })])
    const onNavigate = vi.fn()
    const onOpenSession = vi.fn()
    const onClose = vi.fn()
    render(<ProjectSidebar view="chat" onNavigate={onNavigate} onOpenSession={onOpenSession} onClose={onClose} />)
    const link = within(row('Chat b')).getByRole('button', { name: 'Open project Tetris' })
    expect(link.querySelector('[data-project-badge]')?.textContent).toBe('TE')
    fireEvent.click(link)
    expect(useProjects.getState().selectedId).toBe('p2')
    expect(onNavigate).toHaveBeenCalledWith('project')
    expect(onClose).toHaveBeenCalled()
    expect(onOpenSession).not.toHaveBeenCalled()
    const none = row('Chat n')
    expect(within(none).getByText('No project')).toBeTruthy()
    expect(none.querySelector('[data-project-badge]')).toBeNull()
    expect(within(none).queryByRole('button', { name: /Open project/ })).toBeNull()
  })

  it('a pinned chat shows the pin before its title', () => {
    seed([C('a', 'p1', 'Acme', { pinned: 1 })])
    render(<ProjectSidebar view="chat" onNavigate={vi.fn()} onOpenSession={vi.fn()} />)
    expect(row('Chat a').querySelector('[data-pinned]')).not.toBeNull()
  })
})

describe('a row\'s menu works whichever project is selected', () => {
  it('rename, pin (menu) and Mark as done (its icon) work on a row whose project is not selected', async () => {
    // p1 is selected and its session list is empty: nothing about chat b is in useSessions.
    seed([C('b', 'p2', 'Tetris')])
    ;(api.setPinned as any).mockResolvedValue(undefined)
    ;(api.renameSession as any).mockResolvedValue(undefined)
    ;(api.setDone as any).mockResolvedValue({ ok: true })
    render(<ProjectSidebar view="chat" onNavigate={vi.fn()} onOpenSession={vi.fn()} />)

    openMenu('Chat b')
    fireEvent.click(screen.getByRole('menuitem', { name: 'Pin' }))
    await waitFor(() => expect(api.setPinned).toHaveBeenCalledWith('b', true))
    await waitFor(() => expect(useOpenChats.getState().chats[0].pinned).toBe(1))

    openMenu('Chat b')
    fireEvent.click(screen.getByRole('menuitem', { name: 'Rename' }))
    const input = screen.getByDisplayValue('Chat b')
    fireEvent.change(input, { target: { value: 'Renamed' } })
    await act(async () => { fireEvent.keyDown(input, { key: 'Enter' }) })
    expect(api.renameSession).toHaveBeenCalledWith('b', 'Renamed')
    await waitFor(() => expect(screen.getByText('Renamed')).toBeTruthy())

    fireEvent.click(within(row('Renamed')).getByRole('button', { name: 'Mark as done' }))
    await waitFor(() => expect(api.setDone).toHaveBeenCalledWith('b', true))
    await waitFor(() => expect(screen.queryByText('Renamed')).toBeNull())
  })

  it('Delete works on a row whose project is not selected, after the confirmation', async () => {
    seed([C('b', 'p2', 'Tetris')])
    ;(api.deleteSession as any).mockResolvedValue(undefined)
    render(<ProjectSidebar view="chat" onNavigate={vi.fn()} onOpenSession={vi.fn()} />)
    openMenu('Chat b')
    fireEvent.click(screen.getByRole('menuitem', { name: 'Delete' }))
    await waitFor(() => expect(useConfirm.getState().open).toBe(true))
    expect(api.deleteSession).not.toHaveBeenCalled()
    act(() => useConfirm.getState().respond(true))
    await waitFor(() => expect(api.deleteSession).toHaveBeenCalledWith('b'))
  })

  it.each([
    ['running', { status: 'running' }, 'Stop it first'],
    ['queued', { status: 'queued' }, 'Stop it first'],
    ['waiting on you', { needs_you: 2 }, 'It is waiting on you'],
  ])('the Mark as done icon is disabled with "Stop it first" while running and "It is waiting on you" when needs_you > 0 (%s)',
    (_, extra, reason) => {
      seed([C('b', 'p2', 'Tetris', extra as Partial<OpenChat>)])
      render(<ProjectSidebar view="chat" onNavigate={vi.fn()} onOpenSession={vi.fn()} />)
      const item = within(row('Chat b')).getByRole('button', { name: 'Mark as done' })
      expect(item.getAttribute('aria-disabled')).toBe('true')
      expect(item.getAttribute('title')).toBe(reason)
      fireEvent.click(item)
      expect(api.setDone).not.toHaveBeenCalled()
      // A phone has no hover for the title: the click says why instead.
      expect(useToasts.getState().toasts.map((t) => t.text)).toContain(reason)
    })

  it('Mark as done is enabled on an idle chat with nothing waiting', () => {
    seed([C('b', 'p2', 'Tetris')])
    render(<ProjectSidebar view="chat" onNavigate={vi.fn()} onOpenSession={vi.fn()} />)
    expect(within(row('Chat b')).getByRole('button', { name: 'Mark as done' }).getAttribute('aria-disabled')).toBeNull()
  })
})

describe('the project badge', () => {
  it.each([
    ['Acme', 'AC'], ['yam', 'YA'], ['my app', 'MA'], ['glyph web client', 'GW'], ['x', 'X'],
  ])('reads %s as %s', (name, letters) => {
    render(<ProjectBadge projectId="p1" name={name} />)
    expect(document.querySelector('[data-project-badge]')!.textContent).toBe(letters)
  })

  it('takes its colour from the project id — stable, a theme token, never a hex', () => {
    const { container, rerender } = render(<ProjectBadge projectId="p-123" name="Alpha" />)
    const first = (container.querySelector('[data-project-badge]') as HTMLElement).getAttribute('style')!
    expect(first).toMatch(/var\(--[a-z0-9-]+\)/)
    expect(first).not.toMatch(/#[0-9a-f]{3,8}\b/i)
    rerender(<ProjectBadge projectId="p-123" name="Renamed" />)
    expect((container.querySelector('[data-project-badge]') as HTMLElement).getAttribute('style')).toBe(first)
    const tokens = new Set<string>()
    for (let i = 0; i < 40; i++) {
      const r = render(<ProjectBadge projectId={`proj-${i}`} name="A" />)
      tokens.add(r.container.querySelector('[data-project-badge]')!.getAttribute('style')!)
      r.unmount()
    }
    expect(tokens.size).toBeGreaterThan(1)
  })
})

// The shell's sidebar frame (redesign Task 4, spec §1.4): 248px, booted in after the top bar, and
// every row nudging on hover the same stepped way. The list takes the rest and scrolls; the foot stays.
describe('ProjectSidebar frame', () => {
  it('is 248px wide on the desktop and boots in after the top bar', () => {
    seed([C('a', 'p1', 'Acme')])
    const { container } = render(<ProjectSidebar view="chat" onNavigate={vi.fn()} onOpenSession={vi.fn()} />)
    const aside = container.querySelector('aside')!
    expect(aside.className).toMatch(/md:w-\[248px\]/)
    expect(aside.className).toMatch(/\bg-boot\b/)
    expect(aside.style.getPropertyValue('--g-delay')).toBe('80ms')
  })

  it('gives every row the same stepped hover', () => {
    seed([C('a', 'p1', 'Acme')])
    render(<ProjectSidebar view="chat" onNavigate={vi.fn()} onOpenSession={vi.fn()} />)
    for (const text of ['Chat a', 'Settings']) {
      expect(screen.getByText(text).closest('.g-row'), text).not.toBeNull()
    }
  })

  it('the list takes the rest and scrolls on its own; the foot is outside it', () => {
    seed([C('a', 'p1', 'Acme')])
    const { container } = render(<ProjectSidebar view="chat" onNavigate={vi.fn()} onOpenSession={vi.fn()} />)
    const list = container.querySelector('[data-session-list]') as HTMLElement
    for (const c of ['flex-1', 'min-h-0', 'overflow-y-auto']) expect(list.className.split(/\s+/)).toContain(c)
    expect(list.contains(row('Chat a'))).toBe(true)
    const foot = screen.getByRole('navigation', { name: 'System' })
    expect(list.contains(foot)).toBe(false)
  })
})

// Final review M1: ⌘K "Rename session…" opens the phone drawer to show the row's own editor. Once the
// new title is committed, the drawer must go again instead of staying over the chat.
describe('a rename asked for from ⌘K', () => {
  beforeEach(() => {
    seed([C('s1', 'p1', 'Proj', { title: 'Older' })], [{ id: 's1', title: 'Older' }], 's1')
    ;(api.renameSession as any).mockResolvedValue(undefined)
  })

  it('closes the drawer when the title is committed', async () => {
    const onClose = vi.fn()
    render(<ProjectSidebar view="chat" onNavigate={vi.fn()} onOpenSession={vi.fn()} mobileOpen onClose={onClose} />)
    act(() => useSessions.getState().startRename('s1'))
    const field = screen.getByDisplayValue('Older')
    fireEvent.change(field, { target: { value: 'Newer' } })
    expect(onClose).not.toHaveBeenCalled()
    await act(async () => { fireEvent.keyDown(field, { key: 'Enter' }) })   // the rename's save lands in act
    expect(onClose).toHaveBeenCalledTimes(1)
    expect(api.renameSession).toHaveBeenCalledWith('s1', 'Newer')
    expect(useSessions.getState().sessions[0].title).toBe('Newer')
  })

  it('clears the search filter so a filtered-out chat can still be renamed', async () => {
    render(<ProjectSidebar view="chat" onNavigate={vi.fn()} onOpenSession={vi.fn()} />)
    const field = screen.getByRole('searchbox', { name: 'Search chats' })
    fireEvent.change(field, { target: { value: 'nothing matches' } })
    expect(screen.queryByText('Older')).toBeNull()
    act(() => useSessions.getState().startRename('s1'))
    expect((field as HTMLInputElement).value).toBe('')
    const edit = screen.getByDisplayValue('Older')
    fireEvent.change(edit, { target: { value: 'Newer' } })
    await act(async () => { fireEvent.keyDown(edit, { key: 'Enter' }) })
    expect(api.renameSession).toHaveBeenCalledWith('s1', 'Newer')
    expect(useSessions.getState().renaming).toBeNull()
  })

  it('never leaves a rename request for a chat with no row standing', () => {
    render(<ProjectSidebar view="chat" onNavigate={vi.fn()} onOpenSession={vi.fn()} />)
    act(() => useSessions.getState().startRename('done-chat'))
    expect(useSessions.getState().renaming).toBeNull()
    // and the request does not turn up later, when such a row appears
    act(() => useOpenChats.getState().add(C('done-chat', 'p1', 'Proj', { title: 'Reopened' })))
    expect(screen.queryByDisplayValue('Reopened')).toBeNull()
    expect(screen.getByText('Reopened')).toBeTruthy()
  })

  it('leaves the drawer alone for a rename started from the row’s own menu', async () => {
    const onClose = vi.fn()
    render(<ProjectSidebar view="chat" onNavigate={vi.fn()} onOpenSession={vi.fn()} mobileOpen onClose={onClose} />)
    openMenu('Older')
    fireEvent.click(screen.getByRole('menuitem', { name: 'Rename' }))
    await act(async () => { fireEvent.keyDown(screen.getByDisplayValue('Older'), { key: 'Enter' }) })
    expect(onClose).not.toHaveBeenCalled()
  })
})

describe('the foot, and the rest folded under More', () => {
  beforeEach(() => seed([C('a', 'p1', 'Acme')]))

  it('foot shows Overview, Inbox, Done, Processes, Settings, More in that order', () => {
    render(<ProjectSidebar view="chat" onNavigate={vi.fn()} onOpenSession={vi.fn()} />)
    const foot = screen.getByRole('navigation', { name: 'System' })
    expect(within(foot).getAllByRole('button').map((b) => b.textContent!.replace(/[▸▾\d]/g, '').trim()))
      .toEqual(['Overview', 'Inbox', 'Done', 'Processes', 'Settings', 'More'])
    expect(NAV.some((n) => n.view === 'search')).toBe(false)
    expect([...new Set(NAV.map((n) => n.place))].sort()).toEqual(['bottom', 'more'])
  })

  it('Done goes to the Done view', () => {
    const onNavigate = vi.fn()
    render(<ProjectSidebar view="chat" onNavigate={onNavigate} onOpenSession={vi.fn()} />)
    fireEvent.click(screen.getByRole('button', { name: 'Done' }))
    expect(onNavigate).toHaveBeenCalledWith('done')
  })

  it('Done and Mark as done are not drawn with the run-status check', () => {
    expect(NAV.find((n) => n.view === 'done')?.icon).not.toBe('check')
    render(<ProjectSidebar view="chat" onNavigate={vi.fn()} onOpenSession={vi.fn()} />)
    const { container } = render(<Icon name="check" />)
    const check = container.querySelector('svg')!.innerHTML
    expect(screen.getByRole('button', { name: 'Done' }).querySelector('svg')!.innerHTML).not.toBe(check)
    expect(within(row('Chat a')).getByRole('button', { name: 'Mark as done' }).querySelector('svg')!.innerHTML).not.toBe(check)
  })

  it('folds the set-up-once rows until More is opened', () => {
    render(<ProjectSidebar view="chat" onNavigate={vi.fn()} onOpenSession={vi.fn()} />)
    for (const t of ['Skills & memory', 'Variables', 'Cron jobs', 'Integrations', 'Repos']) expect(screen.queryByText(t), t).toBeNull()
    const more = screen.getByRole('button', { name: /More/ })
    expect(more.getAttribute('aria-expanded')).toBe('false')
    fireEvent.click(more)
    expect(more.getAttribute('aria-expanded')).toBe('true')
    expect(screen.getByText('Repos')).toBeTruthy()
  })

  it('is open by itself while one of its views is on screen', () => {
    render(<ProjectSidebar view="cron" onNavigate={vi.fn()} onOpenSession={vi.fn()} />)
    expect(screen.getByText('Cron jobs').closest('button')!.getAttribute('aria-current')).toBe('page')
  })

  it('remembers being opened', () => {
    const first = render(<ProjectSidebar view="chat" onNavigate={vi.fn()} onOpenSession={vi.fn()} />)
    fireEvent.click(screen.getByRole('button', { name: /More/ }))
    first.unmount()
    render(<ProjectSidebar view="chat" onNavigate={vi.fn()} onOpenSession={vi.fn()} />)
    expect(screen.getByText('Variables')).toBeTruthy()
  })
})
