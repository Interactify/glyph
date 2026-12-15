import { useEffect, useRef, useState } from 'react'
import { api, NO_PROJECT_ID, type OpenChat } from '../lib/api'
import { parseDbTime } from '../lib/relTime'
import { useToasts } from '../store/toasts'
import { EmptyState } from './EmptyState'
import { ProjectBadge } from './ProjectBadge'
import { Button, PanelHeader, ROW } from './ui'

const PAGE = 50

/** Short local form: the time for today, else the date. */
function whenDone(s: string): string {
  const d = new Date(parseDbTime(s))
  if (Number.isNaN(d.getTime())) return ''
  const now = new Date()
  return d.toDateString() === now.toDateString()
    ? d.toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' })
    : d.toLocaleDateString([], { day: 'numeric', month: 'short', year: d.getFullYear() === now.getFullYear() ? undefined : 'numeric' })
}

/** Finished chats, newest first: read one without reopening it, or put it back in the sidebar. */
export function DonePanel({ onOpen }: { onOpen: (projectId: string, sessionId: string) => void }) {
  const [chats, setChats] = useState<OpenChat[]>([])
  const [loaded, setLoaded] = useState(false)
  const [failed, setFailed] = useState(false)
  const [more, setMore] = useState(false)
  const [busy, setBusy] = useState(false)
  // The offset of the next page is the rows still listed: a reopened chat has left the server's
  // done list too, so counting it would skip a row.
  const shown = useRef(0)
  shown.current = chats.length

  const load = async () => {
    setBusy(true)
    try {
      const rows = await api.getDoneChats(PAGE, shown.current)
      setChats((prev) => {
        const have = new Set(prev.map((x) => x.id))
        return [...prev, ...rows.filter((x) => !have.has(x.id))]
      })
      setMore(rows.length === PAGE)
      setFailed(false)
      setLoaded(true)
    } catch {
      setFailed(true)
    } finally {
      setBusy(false)
    }
  }
  useEffect(() => { void load() }, []) // eslint-disable-line react-hooks/exhaustive-deps

  const reopen = async (c: OpenChat) => {
    let r: { ok: boolean; error?: string }
    try {
      r = await api.setDone(c.id, false)
    } catch {
      r = { ok: false }
    }
    if (r.ok) setChats((prev) => prev.filter((x) => x.id !== c.id))
    else useToasts.getState().push(r.error || 'Could not reopen the chat', 'error')
  }

  return (
    <main className="flex-1 flex flex-col bg-[var(--bg)] text-[var(--text)] min-w-0 overflow-y-auto">
      <PanelHeader title="Done" />
      <div className="p-4 space-y-3">
        {failed && (
          <EmptyState title="Could not load done chats" action={<Button size="md" disabled={busy} onClick={() => void load()}>Retry</Button>} />
        )}
        {loaded && !failed && chats.length === 0 && (
          <EmptyState title="No done chats" hint="Chats you mark as done are kept here, and can be reopened." />
        )}
        <ul className="space-y-1">
          {chats.map((c) => {
            const none = c.project_id === NO_PROJECT_ID
            return (
              <li key={c.id} className={`${ROW} px-3 py-2 flex items-center gap-3`}>
                <button type="button" className="flex-1 min-w-0 text-left flex items-center gap-2 cursor-pointer"
                  onClick={() => onOpen(c.project_id, c.id)}>
                  {none
                    ? <span className="shrink-0 text-xs text-[var(--faint)]">No project</span>
                    : <ProjectBadge projectId={c.project_id} name={c.project_name} />}
                  <span className="truncate text-[13px] text-[var(--accent-2)]">{c.title}</span>
                </button>
                {c.done_at && (
                  <time className="shrink-0 text-xs text-[var(--faint)]" dateTime={new Date(parseDbTime(c.done_at)).toISOString().replace('.000Z', 'Z')}>
                    {whenDone(c.done_at)}
                  </time>
                )}
                <Button size="sm" onClick={() => void reopen(c)}>Reopen</Button>
              </li>
            )
          })}
        </ul>
        {more && !failed && <Button size="md" disabled={busy} onClick={() => void load()}>Show more</Button>}
      </div>
    </main>
  )
}
