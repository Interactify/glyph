import { useEffect, useMemo, useRef, useState } from 'react'
import { useSessionState, type ActivityRow } from '../store/sessionState'
import { api, type SpokenBehaviour } from '../lib/api'
import { ToolActionRow } from './ToolAction'
import { liveThreadItem, mergeThread, toolActionFromThread, type ThreadItem } from '../lib/threadRows'

const NO_ROWS: ActivityRow[] = []

type Read = { id: string; rows?: ThreadItem[]; error: string }

/**
 * One sub-agent's rows, for a panel that lists them: what the server has written merged with what
 * this tab saw live. Read when shown; kept up with while it works; read once more after it stops,
 * since its thread is written when it finishes — a panel that read once said "no actions" for a
 * sub-agent that was working.
 *
 * Held by the panel, not in the shared store: the Plan tab opens the running task by itself, and
 * writing every thread it showed into a store nothing ever empties kept a whole plan run's steps —
 * tens of megabytes on a real session — in memory for as long as the page stayed open.
 */
export function useDelegationRows(delegationId: string | null | undefined, sessionId: string | null | undefined,
                                  running: boolean): { rows: ThreadItem[] | undefined; readError: string } {
  const [read, setRead] = useState<Read | null>(null)
  const activity = useSessionState((st) => (sessionId && delegationId ? st.slices[sessionId]?.activity : undefined)) ?? NO_ROWS
  const wasRunning = useRef(running)
  useEffect(() => {
    if (!delegationId) return
    let alive = true
    let latest = 0
    const load = () => {
      const mine = ++latest
      api.delegationEvents(delegationId).then((rows) => {
        // A read that lands after a newer one was asked for, or after the panel moved on to another
        // sub-agent, is not this panel's answer any more.
        if (!alive || mine !== latest) return
        setRead({ id: delegationId, rows: rows as ThreadItem[], error: '' })
      }).catch((e) => {
        if (!alive || mine !== latest) return
        setRead((cur) => ({ id: delegationId, rows: cur?.id === delegationId ? cur.rows : undefined,
                            error: String((e as Error)?.message || e) }))
      })
    }
    load()
    let timer: ReturnType<typeof setInterval> | undefined
    let later: ReturnType<typeof setTimeout> | undefined
    if (running) {
      wasRunning.current = true
      timer = setInterval(load, 5000)
    } else if (wasRunning.current) {
      wasRunning.current = false
      later = setTimeout(load, 2500)
    }
    return () => { alive = false; if (timer) clearInterval(timer); if (later) clearTimeout(later) }
  }, [delegationId, running])
  const mine = read && read.id === delegationId ? read : null
  const rows = useMemo(() => {
    if (!delegationId) return undefined
    const live = activity.filter((r) => r.delegation_id === delegationId).map((r) => liveThreadItem(r, running))
    return mergeThread(mine?.rows, live)
  }, [activity, mine, delegationId, running])
  return { rows, readError: mine?.error || '' }
}

/** A thread row in a panel: a step you can open, or what the sub-agent said. */
export function ThreadLine({ row, sessionId }: { row: ThreadItem; sessionId?: string | null }) {
  const action = useMemo(() => (row.kind === 'message' ? null : toolActionFromThread(row)), [row])
  if (!action) {
    // The thread carries the sub-agent's MESSAGES as well as its steps: what it thought on the way,
    // and what it reported.
    const quiet = row.role === 'thought' || row.role === 'note'
    return (
      <div className="g-cv-block whitespace-pre-wrap break-words" style={{ color: quiet ? 'var(--faint)' : 'var(--text)' }}>
        {row.content}
      </div>
    )
  }
  return (
    <ToolActionRow action={action} sessionId={row.session_id || sessionId}
                   className="g-cv-line min-w-0 text-[11px] font-mono text-[var(--muted)] break-words" />
  )
}

/**
 * Which catalogued behaviours spoke in one sub-agent's run — "spoke: read_loop ×1". Beside the
 * thread, not in it: the thread renders every message row as something the sub-agent said, and a
 * behaviour is the loop's own rule, not the sub-agent's words. The server's rows are written when its
 * run flushes — on a schedule, not at once — so what this tab saw live (the store's per-sub-agent
 * tally) is merged in: a read that raced the flush still shows what spoke. Merged by name, taking
 * the larger count, since both describe the same run and a sum would count one speech twice.
 * Nothing spoke → nothing shown.
 */
export function SpokeLine({ delegationId, running, sessionId }: {
  delegationId: string | null | undefined; running: boolean; sessionId?: string | null }) {
  const [read, setRead] = useState<{ id: string; rows: SpokenBehaviour[] } | null>(null)
  const live = useSessionState((st) => (sessionId && delegationId
    ? st.slices[sessionId]?.spokenBy?.[delegationId] : undefined)) ?? NO_SPOKEN
  useEffect(() => {
    if (!delegationId) return
    let alive = true
    api.delegationBehaviours(delegationId)
      .then((rows) => { if (alive) setRead({ id: delegationId, rows: Array.isArray(rows) ? rows : [] }) })
      .catch(() => { /* a line that could not be read is simply not shown; the thread says its own */ })
    return () => { alive = false }
  }, [delegationId, running])
  const written = read && read.id === delegationId ? read.rows : NO_SPOKEN
  const rows = useMemo(() => mergeSpoken(written, live), [written, live])
  if (!rows.length) return null
  return (
    <div data-testid="spoke-line" className="sys text-[10px] text-[var(--faint)] truncate"
         title="The loop's own rules that spoke in this sub-agent's run, and how often">
      spoke: {rows.map((b) => `${b.name} ×${b.count}`).join(' · ')}
    </div>
  )
}

const NO_SPOKEN: SpokenBehaviour[] = []

/** The server's rows first, then any name only seen live; per name the larger count and tokens. */
export function mergeSpoken(written: SpokenBehaviour[], live: SpokenBehaviour[]): SpokenBehaviour[] {
  if (!live.length) return written
  const out = written.map((w) => {
    const l = live.find((b) => b.name === w.name)
    return l ? { name: w.name, count: Math.max(w.count, l.count), tokens: Math.max(w.tokens, l.tokens) } : w
  })
  for (const l of live) if (!written.some((w) => w.name === l.name)) out.push(l)
  return out
}

export const threadKey = (r: ThreadItem, i: number) => (r.id ? `${r.kind ?? 'tool'}-${r.id}` : `i${i}`)
