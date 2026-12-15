import { memo, useCallback, useEffect, useRef, useState, type CSSProperties, type MouseEvent } from 'react'
import { useProjects } from '../store/projects'
import { askDeleteSession, useSessions } from '../store/sessions'
import { useInbox } from '../store/inbox'
import { useProcesses } from '../store/processes'
import { useOpenChats } from '../store/openChats'
import { useNewChat } from '../store/newChat'
import { useSearch } from '../store/search'
import { useToasts } from '../store/toasts'
import { NO_PROJECT_ID, type OpenChat } from '../lib/api'
import { Icon, type IconName } from './Icon'
import { SESSION_MARK, NEEDS_YOU_MARK } from '../lib/status'
import { useNeedsYou } from '../store/needsYou'
import { RowMenu, type RowAction } from './RowMenu'
import { QueueMini } from './QueuePanel'
import { ProjectBadge } from './ProjectBadge'

export type View = 'chat' | 'knowledge' | 'cron' | 'settings' | 'vars' | 'search' | 'queue' | 'activity' | 'inbox' | 'overview' | 'processes' | 'project' | 'mcp' | 'repos' | 'new-project' | 'done'

/**
 * Every place the sidebar goes, and where in it each one sits. `bottom` stays in reach at the foot,
 * under the chats, and `more` — set up once, visited rarely — folds away behind one row. Search has
 * no row of its own: the field at the top of the list is the way in.
 */
export const NAV: { view: View; icon: IconName; label: string; place: 'more' | 'bottom' }[] = [
  { view: 'overview', icon: 'project', label: 'Overview', place: 'bottom' },
  { view: 'inbox', icon: 'session', label: 'Inbox', place: 'bottom' },
  { view: 'done', icon: 'archive', label: 'Done', place: 'bottom' },
  { view: 'knowledge', icon: 'skills', label: 'Skills & memory', place: 'more' },
  { view: 'vars', icon: 'variables', label: 'Variables', place: 'more' },
  { view: 'cron', icon: 'cron', label: 'Cron jobs', place: 'more' },
  { view: 'processes', icon: 'play', label: 'Processes', place: 'bottom' },
  { view: 'mcp', icon: 'globe', label: 'Integrations', place: 'more' },
  { view: 'repos', icon: 'branch', label: 'Repos', place: 'more' },
  { view: 'settings', icon: 'settings', label: 'Settings', place: 'bottom' },
]

const MORE_KEY = 'glyph.sidebar.more'

const inputCls =
  'w-full bg-[var(--bg)] border border-[var(--border-soft)] px-2 py-1 text-sm outline-none focus:border-[var(--accent)]'

// The row's own controls (Mark as done, the menu) sit quiet until the row is hovered, one of them
// has focus or the menu is open — on a phone, where there is no hover, they are always there. A
// click on them is theirs, never the row's.
const menuSlot = 'shrink-0 inline-flex items-center gap-0.5 md:opacity-0 md:group-hover:opacity-100 md:focus-within:opacity-100 md:has-[[aria-expanded=true]]:opacity-100'
const stop = (e: MouseEvent) => e.stopPropagation()

const isNoProject = (c: OpenChat) => c.project_id === NO_PROJECT_ID
const projectLabel = (c: OpenChat) => (isNoProject(c) ? 'No project' : c.project_name)

export function ProjectSidebar({
  view,
  onNavigate,
  onOpenSession,
  mobileOpen = false,
  onClose,
}: {
  view: View
  onNavigate: (v: View) => void
  /** App's own way into a chat (it selects the project, then the session, race-safe). The sidebar
   *  never opens a session by itself. */
  onOpenSession: (pid: string, sid: string) => void
  mobileOpen?: boolean
  onClose?: () => void
}) {
  const unread = useInbox((s) => s.unread)
  const procCount = useProcesses((s) => s.running.length)
  // Every open chat across projects. A patch to one chat replaces only that chat's object, so the
  // memoised rows of the others skip the render the list itself takes.
  const chats = useOpenChats((s) => s.chats)
  const loaded = useOpenChats((s) => s.loaded)
  const sid = useSessions((s) => s.selectedId)
  const [failed, setFailed] = useState(false)
  const [query, setQuery] = useState('')

  const loadChats = useCallback(() => {
    setFailed(false)
    useOpenChats.getState().load().catch(() => setFailed(true))
  }, [])
  // Once: after that the server's open_chat_* events keep the list current (lib/serverEvents.ts).
  useEffect(() => { loadChats() }, [loadChats])

  // The rows are memoised, so the callbacks they get must not change with every render of the
  // sidebar; they read the latest props through a ref instead.
  const nav = useRef({ onNavigate, onOpenSession, onClose })
  nav.current = { onNavigate, onOpenSession, onClose }
  const openChat = useCallback((pid: string, id: string) => {
    nav.current.onOpenSession(pid, id)
    nav.current.onClose?.()
  }, [])
  // The badge and the project name are the way to a project's page now that the switcher is gone.
  const openProject = useCallback((pid: string) => {
    useProjects.getState().select(pid)
    nav.current.onNavigate('project')
    nav.current.onClose?.()
  }, [])
  // A rename asked for from ⌘K opened the phone drawer to show the row's editor (App); once the
  // title is committed or dropped, the drawer goes again rather than staying over the chat.
  const askedRenameDone = useCallback(() => { nav.current.onClose?.() }, [])

  const newChat = () => useNewChat.getState().open('pick')
  const addProject = () => useNewChat.getState().open('new-project-only')

  const needle = query.trim().toLowerCase()
  const shown = needle
    ? chats.filter((c) => c.title.toLowerCase().includes(needle) || projectLabel(c).toLowerCase().includes(needle))
    : chats

  // ⌘K "Rename session…" opens the row's own editor, so the row must be on screen. A chat the
  // search field hides gets its row back; a request no row can answer (not an open chat) is
  // dropped, so it never lies in wait and throws a later row into edit mode unasked.
  const renaming = useSessions((s) => s.renaming)
  useEffect(() => {
    if (!renaming) return
    if (!chats.some((c) => c.id === renaming)) useSessions.getState().endRename()
    else if (!shown.some((c) => c.id === renaming)) setQuery('')
  }, [renaming, chats, shown])
  // Past the open chats: every chat, done ones and their messages too, in the Search view.
  const searchAll = () => {
    const q = query.trim()
    if (!q) return
    useSearch.getState().setQuery(q)
    void useSearch.getState().run()
    onNavigate('search')
    onClose?.()
  }

  // "More" stays as the person left it; it opens by itself while one of its views is on screen, so
  // the row you are on is never folded away.
  const [moreOpen, setMoreOpen] = useState(() => {
    try { return localStorage.getItem(MORE_KEY) === '1' } catch { return false }
  })
  const toggleMore = () => {
    const next = !moreOpen
    setMoreOpen(next)
    try { localStorage.setItem(MORE_KEY, next ? '1' : '0') } catch { /* a convenience only */ }
  }
  const inMore = NAV.some((n) => n.place === 'more' && n.view === view)
  const showMore = moreOpen || inMore

  const navRow = (n: (typeof NAV)[number], indent = false) => (
    <button
      key={n.view}
      type="button"
      aria-current={view === n.view ? 'page' : undefined}
      className={`px-2 py-1.5 g-row cursor-pointer hover:bg-[var(--border)] flex items-center gap-2 text-left w-full ${indent ? 'pl-4' : ''} ${view === n.view ? 'bg-[var(--panel)] text-[var(--text)]' : 'text-[var(--muted)] hover:text-[var(--text)]'}`}
      onClick={() => { onNavigate(n.view); onClose?.() }}
    >
      <Icon name={n.icon} size={15} />
      <span className="flex-1">{n.label}</span>
      {n.view === 'inbox' && unread > 0 && <Count n={unread} />}
      {n.view === 'processes' && procCount > 0 && <Count n={procCount} />}
    </button>
  )

  const iconBtn = 'shrink-0 p-1.5 text-[var(--muted)] hover:text-[var(--accent)] g-press'

  return (
    // The frame (spec §1.4): 248px, a touch translucent on the desktop so the field behind the shell
    // reads through it (opaque as a phone drawer, where it lies over the conversation), booted in
    // just after the top bar. Top to bottom: the queue, the search row, every open chat — which gets
    // whatever height is left — and the rest at the foot.
    <aside
      className={`g-boot fixed inset-y-0 left-0 z-50 w-72 max-w-[85vw] g-drawer ${mobileOpen ? 'translate-x-0' : '-translate-x-full'} md:static md:z-auto md:w-[248px] md:max-w-none md:translate-x-0 md:shrink-0 bg-[var(--sidebar)] md:bg-[color-mix(in_srgb,var(--sidebar)_85%,transparent)] border-r border-[var(--border)] text-[var(--text)] px-2.5 py-3.5 flex flex-col gap-0.5 text-[13px] overflow-y-auto`}
      style={{ '--g-delay': '80ms' } as CSSProperties}
    >
      <QueueMini onOpenSession={openChat} />

      <div className="flex items-center gap-0.5 pb-1.5">
        <label className="flex-1 min-w-0 flex items-center gap-1.5 px-2 py-1 border border-[var(--border-soft)] bg-[var(--bg)] focus-within:border-[var(--accent)]">
          <Icon name="search" size={13} className="text-[var(--faint)]" />
          <input
            type="search"
            aria-label="Search chats"
            placeholder="Search…"
            className="g-no-ring flex-1 min-w-0 bg-transparent outline-none text-[13px] text-[var(--text)] placeholder:text-[var(--faint)]"
            value={query}
            onChange={(e) => setQuery(e.target.value)}
            onKeyDown={(e) => {
              if (e.key === 'Enter') { e.preventDefault(); searchAll() }
              if (e.key === 'Escape' && query) { e.preventDefault(); setQuery('') }
            }}
          />
        </label>
        <button type="button" className={iconBtn} title="Add project" aria-label="Add project" onClick={addProject}>
          <Icon name="folder-plus" size={15} />
        </button>
        <button type="button" className={iconBtn} title="New chat" aria-label="New chat" onClick={newChat}>
          <Icon name="edit" size={15} />
        </button>
      </div>

      {/* The chats take whatever height is left and scroll on their own, so the rows at the foot stay
          where they are however many chats are open. */}
      <div data-session-list="" className="flex-1 min-h-0 overflow-y-auto flex flex-col gap-0.5">
        {shown.map((c) => (
          <SessionRow key={c.id} chat={c} active={c.id === sid && view === 'chat'} onOpen={openChat}
                      onOpenProject={openProject} onAskedRenameDone={askedRenameDone} />
        ))}
        {needle && (
          <button type="button" className="g-row px-2 py-1.5 text-left text-xs text-[var(--muted)] hover:text-[var(--accent)] hover:bg-[var(--border)]"
                  onClick={searchAll}>
            Search all chats ↵
          </button>
        )}
        {!needle && chats.length === 0 && failed && (
          <button type="button" className="px-2 py-1.5 text-left text-xs text-[var(--faint)] hover:text-[var(--accent)]" onClick={loadChats}>
            Could not load the chats — try again
          </button>
        )}
        {!needle && chats.length === 0 && loaded && !failed && (
          <button type="button" className="px-2 py-1.5 text-left text-xs text-[var(--faint)] hover:text-[var(--accent)]" onClick={newChat}>
            No open chats — start one
          </button>
        )}
      </div>

      <nav aria-label="System" className="flex flex-col gap-0.5 pt-3 mt-2 border-t border-[var(--border-soft)]">
        {NAV.filter((n) => n.place === 'bottom').map((n) => navRow(n))}
        <button
          type="button"
          aria-expanded={showMore}
          className="px-2 py-1.5 g-row cursor-pointer hover:bg-[var(--border)] flex items-center gap-2 text-left w-full text-[var(--muted)] hover:text-[var(--text)]"
          onClick={toggleMore}
          title={inMore ? 'Open while one of its views is on screen' : undefined}
        >
          <Icon name="menu" size={15} />
          <span className="flex-1">More</span>
          <span aria-hidden="true" className="text-[var(--faint)]">{showMore ? '▾' : '▸'}</span>
        </button>
        {showMore && NAV.filter((n) => n.place === 'more').map((n) => navRow(n, true))}
      </nav>
    </aside>
  )
}

function Count({ n }: { n: number }) {
  return (
    <span className="ml-auto text-[10px] font-semibold bg-[var(--accent)] text-[var(--on-accent)] px-1.5 py-0.5 leading-none">
      {n}
    </span>
  )
}

/**
 * What a session is doing, in one mark: the equalizer while it runs, ✓ done, ✗ failed, and ◆ in warn
 * — pulsing — when a prompt is really waiting on the person (which wins over running: a run held on
 * an approval is waiting for you, not working). Every mark is an image with its word, so a screen
 * reader hears "running", not three empty bars.
 */
function SessionMark({ status, needsYou }: { status: string; needsYou: boolean }) {
  const box = 'shrink-0 w-3.5 inline-flex justify-center'
  if (needsYou) {
    return (
      <span data-session-mark="" role="img" aria-label={NEEDS_YOU_MARK.label}
            className={`${box} ${NEEDS_YOU_MARK.cls}`} style={{ '--g-pulse-color': 'var(--warn)' } as CSSProperties}>
        {NEEDS_YOU_MARK.glyph}
      </span>
    )
  }
  const m = SESSION_MARK[status] ?? SESSION_MARK.idle
  if (status === 'running') {
    return (
      <span data-session-mark="" role="img" aria-label={m.label} className={`g-eq ${box} ${m.cls}`}>
        <i /><i /><i />
      </span>
    )
  }
  return (
    <span data-session-mark="" role="img" aria-label={m.label} className={`${box} ${m.cls}`}>{m.glyph}</span>
  )
}

const toastFailure = (what: string) => () => useToasts.getState().push(`Could not ${what}`, 'error')

/**
 * One open chat in the sidebar: its project (badge and name, the way to the project page) and mark on
 * the first line, its title on the second. Everything it shows comes from its `chat`, from the
 * open-chats store — never from `useSessions`, which holds only the selected project's sessions — so
 * a chat of any project can be pinned, renamed, marked done or deleted from here. Memoised: a change
 * to another chat does not render it.
 */
export const SessionRow = memo(function SessionRow({
  chat,
  active,
  onOpen,
  onOpenProject,
  onAskedRenameDone,
}: {
  chat: OpenChat
  active: boolean
  onOpen: (pid: string, sid: string) => void
  onOpenProject: (pid: string) => void
  /** Called when an edit that ⌘K asked for (not the row's own menu) ends. */
  onAskedRenameDone?: () => void
}) {
  const selected = useSessions((st) => st.selectedId === chat.id)
  // The session on screen is read from its live prompts; any other from the server's count, kept by
  // `session_needs_you` (into both useWaiting and this chat).
  const needsYou = useNeedsYou(chat.id, selected) || (!selected && (chat.needs_you ?? 0) > 0)
  const [editing, setEditing] = useState(false)
  const [title, setTitle] = useState(chat.title)
  // ⌘K "Rename session…" asks for this row's own inline editor (store/sessions.ts `renaming`).
  // A boolean selector, so no other row renders when it is asked.
  const renameAsked = useSessions((st) => st.renaming === chat.id)
  const askedFromOutside = useRef(false)
  useEffect(() => {
    if (!renameAsked) return
    const current = useOpenChats.getState().chats.find((x) => x.id === chat.id)
    if (current) { setTitle(current.title); setEditing(true); askedFromOutside.current = true }
    useSessions.getState().endRename()
  }, [renameAsked, chat.id])
  const endEdit = () => {
    setEditing(false)
    if (askedFromOutside.current) { askedFromOutside.current = false; onAskedRenameDone?.() }
  }

  if (editing) {
    const commit = () => {
      const t = title.trim()
      endEdit()
      if (t && t !== chat.title) useOpenChats.getState().rename(chat.id, t).catch(toastFailure('rename it'))
      else setTitle(chat.title)
    }
    return (
      <input
        autoFocus
        className={inputCls}
        value={title}
        onChange={(e) => setTitle(e.target.value)}
        onKeyDown={(e) => {
          if (e.key === 'Enter') commit()
          if (e.key === 'Escape') { endEdit(); setTitle(chat.title) }
        }}
        onBlur={commit}
      />
    )
  }

  // The server refuses these two with the same words (PATCH /api/sessions/{id} done); the item says
  // so up front instead of failing after the click.
  // `needsYou` already falls back to the server's count for a row not on screen; the one on screen
  // goes by its live prompts, as its mark does.
  const notDone = chat.status === 'running' || chat.status === 'queued' ? 'Stop it first'
    : needsYou ? 'It is waiting on you'
    : undefined
  const actions: RowAction[] = [
    { key: 'pin', label: chat.pinned ? 'Unpin' : 'Pin', icon: 'pin',
      onSelect: () => { useOpenChats.getState().togglePin(chat.id).catch(toastFailure(chat.pinned ? 'unpin it' : 'pin it')) } },
    { key: 'rename', label: 'Rename', icon: 'edit', onSelect: () => { setTitle(chat.title); setEditing(true) } },
    { key: 'delete', label: 'Delete', icon: 'delete', danger: true,
      onSelect: () => { void askDeleteSession(chat.id, chat.title) } },
  ]

  const noProject = isNoProject(chat)
  return (
    <div
      data-session-row=""
      className={`group flex items-center gap-2 px-2 py-1 g-row cursor-pointer border ${active ? 'border-[var(--border-soft)] text-[var(--text)]' : 'border-transparent text-[var(--muted)] hover:text-[var(--text)] hover:bg-[var(--border)]'}`}
      onClick={() => onOpen(chat.project_id, chat.id)}
    >
      <div className="flex-1 min-w-0 flex flex-col">
        <div className="flex items-center gap-1.5 text-[11px] min-w-0">
          {noProject ? (
            <span className="flex-1 truncate text-[var(--faint)]">No project</span>
          ) : (
            <button
              type="button"
              aria-label={`Open project ${chat.project_name}`}
              title="Open the project (parts, dev env, settings)"
              className="flex-1 min-w-0 flex items-center gap-1.5 text-left text-[var(--muted)] hover:text-[var(--accent)]"
              onClick={(e) => { e.stopPropagation(); onOpenProject(chat.project_id) }}
            >
              <ProjectBadge projectId={chat.project_id} name={chat.project_name} />
              <span className="truncate">{chat.project_name}</span>
            </button>
          )}
          <SessionMark status={chat.status} needsYou={needsYou} />
        </div>
        <div className="flex items-center gap-1 min-w-0">
          {chat.pinned ? <span data-pinned="" className="shrink-0 inline-flex"><Icon name="pin" size={11} className="text-[var(--warn)]" /></span> : null}
          <span className="flex-1 truncate">{chat.title}</span>
          {chat.category && (
            <span className="text-[9px] bg-[var(--accent-soft)] text-[var(--accent-2)] px-1 shrink-0">{chat.category}</span>
          )}
        </div>
      </div>
      <span className={menuSlot} onClick={stop}>
        <RowMenu label="Session actions" actions={actions} />
        {/* One click, at the far edge, the way out of the list. While it cannot be taken it stays,
            greyed, and a click says why — a phone has no hover to show the title on. */}
        <button
          type="button"
          aria-label="Mark as done"
          aria-disabled={notDone ? 'true' : undefined}
          title={notDone ?? 'Mark as done'}
          className={`p-1 g-press ${notDone ? 'text-[var(--faint)] cursor-not-allowed' : 'text-[var(--muted)] hover:text-[var(--accent)]'}`}
          onClick={() => {
            if (notDone) useToasts.getState().push(notDone, 'info')
            else void useOpenChats.getState().markDone(chat.id)
          }}
        >
          <Icon name="archive" size={13} />
        </button>
      </span>
    </div>
  )
})
