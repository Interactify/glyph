import { Profiler } from 'react'
import { render, screen, fireEvent, waitFor, act, within } from '@testing-library/react'
import { describe, it, expect, vi, beforeEach } from 'vitest'
import { ProjectSidebar, SessionRow } from './ProjectSidebar'
import { useProjects } from '../store/projects'
import { useSessions } from '../store/sessions'
import { useParts } from '../store/parts'
import { useApprovals } from '../store/approvals'
import { usePasswords } from '../store/passwords'
import { useClarify } from '../store/clarify'
import { useBlocked } from '../store/blocked'
import { useVerify } from '../store/verify'
import { useConfirm } from '../store/confirm'
import { useSessionState } from '../store/sessionState'
import { useWaiting } from '../store/needsYou'
import { useOpenChats } from '../store/openChats'
import { api, type OpenChat } from '../lib/api'
vi.mock('../lib/api')

// Redesign A2 Task 3 — the sidebar of the Terminal Night artboard, each chat marked with what it is
// doing. Since the open-chats sidebar the list is every open chat across projects (useOpenChats); the
// glyph is read off its status (patched by `session_status`), and "needs you" only for a prompt that
// is really waiting — a line that replaces a transcript must not lie.

const S = (id: string, status: string, extra: Record<string, unknown> = {}) =>
  ({ id, project_id: 'p1', project_name: 'Alpha', project_hidden: 0, title: `Session ${id}`, status,
     pinned: 0, needs_you: 0, ...extra }) as OpenChat

/** The chats are open chats AND the selected project's sessions (p1 is selected). */
function seed(sessions: OpenChat[], selectedId: string | null = null) {
  useProjects.setState({ projects: [{ id: 'p1', name: 'Alpha', role: '' } as any], selectedId: 'p1' })
  useSessions.setState({ sessions, selectedId, renaming: null })
  useOpenChats.setState({ chats: sessions, loaded: true })
}

/** One row as the sidebar feeds it: its own chat from the store, so a change to another chat (a new
 *  object for that chat only) leaves this one's props alone. */
function OneRow({ id }: { id: string }) {
  const chat = useOpenChats((s) => s.chats.find((c) => c.id === id))
  return chat ? <SessionRow chat={chat} active={false} onOpen={() => {}} onOpenProject={() => {}} /> : null
}

const row = (id: string) => screen.getByText(`Session ${id}`).closest('[data-session-row]') as HTMLElement
const mark = (id: string) => row(id).querySelector('[data-session-mark]') as HTMLElement

beforeEach(() => {
  vi.resetAllMocks()
  useParts.setState({ selectedId: null } as any)
  useApprovals.setState({ pending: [] })
  usePasswords.setState({ pending: [] })
  useClarify.setState({ pending: [] })
  useBlocked.setState({ pending: [] } as any)
  useVerify.setState({ escalations: [] } as any)
  useSessionState.setState({ slices: {} } as any)
  useWaiting.setState({ bySession: {}, seq: 0, at: {} })
  useOpenChats.setState({ load: vi.fn(async () => {}) })   // seeded instead
})

describe('the sidebar, as the artboard draws it', () => {
  it('leads each chat with its project and mark, its title on the line below', () => {
    seed([S('a', 'idle')], 'a')
    render(<ProjectSidebar view="chat" onNavigate={vi.fn()} onOpenSession={vi.fn()} />)
    const first = within(row('a')).getByText('Alpha').closest('button')!.parentElement!
    expect(first.contains(mark('a'))).toBe(true)
    expect(first.contains(screen.getByText('Session a'))).toBe(false)
  })

  it('shows the equalizer — three stepped bars — for a running session', () => {
    seed([S('a', 'running')], 'a')
    render(<ProjectSidebar view="chat" onNavigate={vi.fn()} onOpenSession={vi.fn()} />)
    const eq = mark('a')
    expect(eq.className).toContain('g-eq')
    expect(eq.children.length).toBe(3)
    expect(eq.getAttribute('aria-label')).toBe('running')
    expect(eq.className).toContain('text-[var(--accent)]')
    expect(eq.textContent).not.toContain('✓')
  })

  it('never shows the equalizer on a finished session: ✓ in success', () => {
    seed([S('a', 'done')], 'a')
    render(<ProjectSidebar view="chat" onNavigate={vi.fn()} onOpenSession={vi.fn()} />)
    expect(row('a').querySelector('.g-eq')).toBeNull()
    expect(mark('a').textContent).toBe('✓')
    expect(mark('a').className).toContain('text-[var(--success)]')
    expect(mark('a').getAttribute('aria-label')).toBe('done')
  })

  it('marks a failed session ✗ in danger, never ✓', () => {
    seed([S('a', 'error')], 'a')
    render(<ProjectSidebar view="chat" onNavigate={vi.fn()} onOpenSession={vi.fn()} />)
    expect(mark('a').textContent).toBe('✗')
    expect(mark('a').className).toContain('text-[var(--danger)]')
    expect(mark('a').getAttribute('aria-label')).toBe('failed')
  })

  it('follows the status as the server moves it: running → done drops the equalizer', () => {
    seed([S('a', 'running')], 'a')
    render(<ProjectSidebar view="chat" onNavigate={vi.fn()} onOpenSession={vi.fn()} />)
    expect(row('a').querySelector('.g-eq')).not.toBeNull()
    act(() => useOpenChats.getState().patch('a', { status: 'done' }))
    expect(row('a').querySelector('.g-eq')).toBeNull()
    expect(mark('a').textContent).toBe('✓')
  })

  it.each([
    ['an approval', () => useApprovals.setState({ pending: [{ id: 'x', command: 'rm -rf build' }] })],
    ['a sudo password', () => usePasswords.setState({ pending: [{ id: 'x', prompt: 'sudo' }] })],
    ['a question', () => useClarify.setState({ pending: [{ id: 'x', question: 'Which?', options: [], multi: false }] })],
    ['an escalation', () => useVerify.setState({ escalations: [{ id: 'x', feedback: 'no' }] } as any)],
    ['a blocked task card', () => useBlocked.setState({ pending: [{ id: 'x', task_id: 't', title: 'T', feedback: '', session_id: 'a' }] } as any)],
  ])('says "needs you" (◆ in warn, pulsing) when %s is waiting on the session on screen', (_, raise) => {
    seed([S('a', 'running')], 'a')
    raise()
    render(<ProjectSidebar view="chat" onNavigate={vi.fn()} onOpenSession={vi.fn()} />)
    expect(mark('a').textContent).toBe('◆')
    expect(mark('a').getAttribute('aria-label')).toBe('needs you')
    expect(mark('a').className).toContain('text-[var(--warn)]')
    expect(mark('a').className).toContain('g-pulse')
    // waiting on the person is not "working": no equalizer while a prompt stands
    expect(row('a').querySelector('.g-eq')).toBeNull()
  })

  it('does not say "needs you" without a real prompt — not for a blocked status alone', () => {
    seed([S('a', 'blocked')], 'a')
    render(<ProjectSidebar view="chat" onNavigate={vi.fn()} onOpenSession={vi.fn()} />)
    expect(mark('a').textContent).not.toBe('◆')
    expect(mark('a').className).not.toContain('g-pulse')
  })

  it("never pins the selected session's prompt on another session", () => {
    // The prompt stores hold the prompts of the session on screen only (App reads them per session).
    seed([S('a', 'running'), S('b', 'running')], 'a')
    useApprovals.setState({ pending: [{ id: 'x', command: 'ls' }] })
    render(<ProjectSidebar view="chat" onNavigate={vi.fn()} onOpenSession={vi.fn()} />)
    expect(mark('a').textContent).toBe('◆')
    expect(mark('b').className).toContain('g-eq')
  })

  // Parallel C4 Task 5 + final fix I4: with several projects running, a session waiting on the
  // person is marked from the server's own count of its open prompts (`needs_you`), kept for EVERY
  // session — not only the listed project's — by /api/overview and the `session_needs_you` event.
  it('marks a background session ◆ from the server\'s count of its open prompts', () => {
    seed([S('a', 'running'), S('b', 'running')], 'a')
    useWaiting.getState().set('b', 'p1', 2)
    render(<ProjectSidebar view="chat" onNavigate={vi.fn()} onOpenSession={vi.fn()} />)
    expect(mark('b').textContent).toBe('◆')
    expect(mark('b').getAttribute('aria-label')).toBe('needs you')
    expect(mark('b').className).toContain('g-pulse')
    expect(mark('a').className).toContain('g-eq')          // the one on screen has no prompt
  })

  it('drops the mark when the count goes to zero, and a count of zero never marks', () => {
    seed([S('a', 'idle'), S('b', 'running'), S('c', 'done')], 'a')
    useWaiting.getState().set('b', 'p1', 1)
    useWaiting.getState().set('c', 'p1', 0)
    render(<ProjectSidebar view="chat" onNavigate={vi.fn()} onOpenSession={vi.fn()} />)
    expect(mark('b').textContent).toBe('◆')
    expect(mark('c').textContent).toBe('✓')
    act(() => useWaiting.getState().set('b', 'p1', 0))
    expect(mark('b').className).toContain('g-eq')
  })

  it('marks a chat ◆ from its own needs_you, as the server listed it', () => {
    seed([S('a', 'running'), S('b', 'idle', { needs_you: 1 })], 'a')
    render(<ProjectSidebar view="chat" onNavigate={vi.fn()} onOpenSession={vi.fn()} />)
    expect(mark('b').textContent).toBe('◆')
    act(() => useOpenChats.getState().patch('b', { needs_you: 0 }))
    expect(mark('b').textContent).not.toBe('◆')
  })

  it('a count change of one session renders no other row', () => {
    seed([S('a', 'idle'), S('b', 'running'), S('c', 'running')], 'a')
    const renders: Record<string, number> = {}
    const count = (id: string) => () => { renders[id] = (renders[id] ?? 0) + 1 }
    render(<>{['a', 'b', 'c'].map((id) => (
      <Profiler key={id} id={id} onRender={count(id)}><OneRow id={id} /></Profiler>
    ))}</>)
    const before = { ...renders }
    act(() => useWaiting.getState().set('b', 'p1', 1))
    expect(renders.b).toBeGreaterThan(before.b)
    expect(renders.a).toBe(before.a)
    expect(renders.c).toBe(before.c)
  })

  // The closed switcher used to carry the count of every OTHER project's prompts, because it hid
  // them. The list hides none: a chat of another project that waits on you is a row with its own ◆.
  it('a chat of another project that waits on you is in the list with its own ◆', () => {
    seed([S('a', 'idle')], 'a')
    useOpenChats.setState({ chats: [S('a', 'idle'), S('x', 'running', { project_id: 'p2', project_name: 'Beta' })] })
    render(<ProjectSidebar view="chat" onNavigate={vi.fn()} onOpenSession={vi.fn()} />)
    expect(mark('x').className).toContain('g-eq')
    act(() => useWaiting.getState().set('x', 'p2', 2))
    expect(mark('x').textContent).toBe('◆')
    expect(within(row('x')).getByText('Beta')).toBeTruthy()
    expect(mark('a').textContent).not.toBe('◆')
  })

  it("a blocked card of another session does not mark this one", () => {
    seed([S('a', 'idle')], 'a')
    useBlocked.setState({ pending: [{ id: 'x', task_id: 't', title: 'T', feedback: '', session_id: 'zzz' }] } as any)
    render(<ProjectSidebar view="chat" onNavigate={vi.fn()} onOpenSession={vi.fn()} />)
    expect(mark('a').textContent).not.toBe('◆')
  })

  it('frames the active row in --border-soft, and only that one', () => {
    seed([S('a', 'idle'), S('b', 'idle')], 'a')
    render(<ProjectSidebar view="chat" onNavigate={vi.fn()} onOpenSession={vi.fn()} />)
    expect(row('a').className).toContain('border-[var(--border-soft)]')
    expect(row('b').className).not.toContain('border-[var(--border-soft)]')
    expect(row('a').className).toContain('g-row')
    expect(row('b').className).toContain('g-row')
  })

  it('opens a session on a click, through App’s openSession', () => {
    seed([S('a', 'idle'), S('b', 'idle')], 'a')
    const onOpenSession = vi.fn()
    render(<ProjectSidebar view="chat" onNavigate={vi.fn()} onOpenSession={onOpenSession} />)
    fireEvent.click(screen.getByText('Session b'))
    expect(onOpenSession).toHaveBeenCalledWith('p1', 'b')
  })
})

// The row's secondary actions (pin, rename, mark as done, delete) left the row for its RowMenu. Each
// is reached through the menu, and opening the menu does not open the session.
describe('a session row keeps its actions in its menu', () => {
  const openMenu = (id: string) => fireEvent.click(within(row(id)).getByRole('button', { name: 'Session actions' }))

  it('pins from the menu', async () => {
    seed([S('a', 'idle')], 'a')
    ;(api.setPinned as any).mockResolvedValue(undefined)
    const onNavigate = vi.fn()
    render(<ProjectSidebar view="project" onNavigate={onNavigate} onOpenSession={vi.fn()} />)
    openMenu('a')
    expect(onNavigate).not.toHaveBeenCalled()
    fireEvent.click(screen.getByRole('menuitem', { name: 'Pin' }))
    await waitFor(() => expect(api.setPinned).toHaveBeenCalledWith('a', true))
  })

  it('unpins a pinned session from the menu', async () => {
    seed([S('a', 'idle', { pinned: 1 })], 'a')
    ;(api.setPinned as any).mockResolvedValue(undefined)
    render(<ProjectSidebar view="chat" onNavigate={vi.fn()} onOpenSession={vi.fn()} />)
    openMenu('a')
    fireEvent.click(screen.getByRole('menuitem', { name: 'Unpin' }))
    await waitFor(() => expect(api.setPinned).toHaveBeenCalledWith('a', false))
  })

  it('renames from the menu', async () => {
    seed([S('a', 'idle')], 'a')
    ;(api.renameSession as any).mockResolvedValue(undefined)
    render(<ProjectSidebar view="chat" onNavigate={vi.fn()} onOpenSession={vi.fn()} />)
    openMenu('a')
    fireEvent.click(screen.getByRole('menuitem', { name: 'Rename' }))
    const input = screen.getByDisplayValue('Session a')
    fireEvent.change(input, { target: { value: 'Renamed' } })
    fireEvent.keyDown(input, { key: 'Enter' })
    await waitFor(() => expect(api.renameSession).toHaveBeenCalledWith('a', 'Renamed'))
  })

  it('deletes from the menu, after the confirmation', async () => {
    seed([S('a', 'idle')], 'a')
    ;(api.deleteSession as any).mockResolvedValue(undefined)
    render(<ProjectSidebar view="chat" onNavigate={vi.fn()} onOpenSession={vi.fn()} />)
    openMenu('a')
    fireEvent.click(screen.getByRole('menuitem', { name: 'Delete' }))
    await waitFor(() => expect(useConfirm.getState().open).toBe(true))
    act(() => useConfirm.getState().respond(true))
    await waitFor(() => expect(api.deleteSession).toHaveBeenCalledWith('a'))
  })

  it('holds Pin, Rename and Delete, in that order', () => {
    seed([S('a', 'idle')], 'a')
    render(<ProjectSidebar view="chat" onNavigate={vi.fn()} onOpenSession={vi.fn()} />)
    openMenu('a')
    expect(screen.getAllByRole('menuitem').map((m) => m.textContent)).toEqual(['Pin', 'Rename', 'Delete'])
  })

  it('puts Mark as done on the row itself, as its last control, at the far right', () => {
    seed([S('a', 'idle')], 'a')
    render(<ProjectSidebar view="chat" onNavigate={vi.fn()} onOpenSession={vi.fn()} />)
    const buttons = within(row('a')).getAllByRole('button')
    expect(buttons[buttons.length - 1]).toHaveAccessibleName('Mark as done')
  })

  it('floats the open menu over the list instead of lengthening it', () => {
    seed([S('a', 'idle')], 'a')
    render(<ProjectSidebar view="chat" onNavigate={vi.fn()} onOpenSession={vi.fn()} />)
    openMenu('a')
    const menu = screen.getByRole('menu')
    expect(document.querySelector('[data-session-list]')!.contains(menu)).toBe(false)
    expect(menu.className).toContain('fixed')
  })

  it('no longer lines the row with hover buttons', () => {
    seed([S('a', 'idle')], 'a')
    render(<ProjectSidebar view="chat" onNavigate={vi.fn()} onOpenSession={vi.fn()} />)
    expect(within(row('a')).queryByRole('button', { name: 'Pin' })).toBeNull()
    expect(within(row('a')).queryByRole('button', { name: 'Rename' })).toBeNull()
    expect(within(row('a')).queryByRole('button', { name: 'Delete' })).toBeNull()
  })
})

// The project row and its "Delete project" menu went with the switcher; ⌘K "Delete project…"
// stays the way to it (App.test.tsx).

// Spec §3: a token in session A must not re-render session B's row. A patch to one chat replaces
// only that chat's object, and the row is memoised on it.
describe('a row renders for its own session only', () => {
  it('is memoised, so the list re-rendering for one chat skips the others', () => {
    expect((SessionRow as unknown as { $$typeof: symbol }).$$typeof).toBe(Symbol.for('react.memo'))
  })

  it('a status change in A does not re-render B', () => {
    seed([S('a', 'running'), S('b', 'running')], 'a')
    const renders: Record<string, number> = { a: 0, b: 0 }
    const count = (id: string) => () => { renders[id]++ }
    render(
      <>
        <Profiler id="a" onRender={count('a')}><OneRow id="a" /></Profiler>
        <Profiler id="b" onRender={count('b')}><OneRow id="b" /></Profiler>
      </>,
    )
    const before = { ...renders }
    act(() => useOpenChats.getState().patch('a', { status: 'done' }))
    expect(renders.a).toBeGreaterThan(before.a)
    expect(renders.b).toBe(before.b)
  })

  it('a token streaming into a session does not re-render the sidebar', () => {
    seed([S('a', 'running'), S('b', 'running')], 'a')
    let commits = 0
    render(<Profiler id="side" onRender={() => { commits++ }}><ProjectSidebar view="chat" onNavigate={vi.fn()} onOpenSession={vi.fn()} /></Profiler>)
    const before = commits
    act(() => {
      useSessionState.getState().handleEvent({ type: 'assistant_token', delta: 'hello', session_id: 'a' } as any)
    })
    act(() => {
      useSessionState.setState((s: any) => ({ slices: { ...s.slices, a: { ...(s.slices.a ?? {}), draft: 'hello world' } } }))
    })
    expect(commits).toBe(before)
  })
})
