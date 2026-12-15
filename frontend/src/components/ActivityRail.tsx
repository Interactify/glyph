import { useState } from 'react'
import { useSessionState, EMPTY_SLICE, type ActivityRow } from '../store/sessionState'
import { useQueue } from '../store/queue'
import { ActivityRow as ActivityRowComponent } from './ActivityRow'
import { StatusGlyph } from './StatusGlyph'
import { STATUS_GLYPH, QUEUED_GLYPH } from '../lib/status'
import { type View } from './ProjectSidebar'
import { ActionsSection } from './Actions'
import { DelegationTreePane } from './DelegationTreePane'
import { OlderRows } from './ActivityPanel'
import { useHeadWindow } from '../lib/useWindowedRows'

const RECENT = 5 // show the 5 newest by default; the rest fold away

export function ActivityRail({
  sessionId,
  onOpenSession,
  onNavigate,
  open,
  onClose,
}: {
  sessionId: string | null
  onOpenSession: (pid: string, sid: string) => void
  onNavigate: (v: View) => void
  /** Hidden until asked for, on every width (store/rail.ts owns the choice and the auto-open). */
  open: boolean
  onClose?: () => void
}) {
  // The activity list only — the slice around it changes on every streamed token.
  const rows = useSessionState((s) => ((sessionId ? s.slices[sessionId] : undefined) ?? EMPTY_SLICE).activity)
  const { items: queue, paused, pause, resume } = useQueue()

  // Closed means ABSENT, not collapsed: it takes no width, and there is nothing in it to tab into.
  // What in it needs the person opens it (store/rail.ts), so nothing waits unseen in a closed rail.
  if (!open) return null

  return (
    // An overlay drawer on a phone, a column at md+. It is revealed with g-boot (motion.css), so the
    // person's motion setting governs it like every other entrance.
    <aside aria-label="Activity" className="g-boot fixed inset-y-0 right-0 z-50 w-72 max-w-[85vw] md:static md:z-auto md:w-64 md:max-w-none md:shrink-0 bg-[var(--rail)] text-[var(--text)] p-3 overflow-y-auto border-l border-[var(--border)] space-y-4">
      {/* Top of the rail: things waiting for the user, then the sub-agent tree (both stay put
          instead of scrolling away in the chat). */}
      <ActionsSection />
      <DelegationTreePane sessionId={sessionId} />

      <div>
        <div className="flex items-center justify-between mb-2">
          <span className="eyebrow">Queue</span>
          <div className="flex items-center gap-2">
            <button className="text-[10px] text-[var(--accent)] hover:underline"
                    onClick={() => (paused ? resume() : pause())}>
              {paused ? '▶ Resume' : '⏸ Pause'}
            </button>
            <button className="text-[10px] text-[var(--faint)] hover:text-[var(--muted)]"
                    onClick={() => { onNavigate('queue'); onClose?.() }}>View all</button>
          </div>
        </div>
        {queue.length === 0 && <div className="text-[var(--faint)] text-xs">Empty.</div>}
        <div className="space-y-1">
          {queue.map((q) => (
            // One line, like every rail row: what it is doing, the run, and whose project it is.
            <button
              key={q.session_id}
              className="g-row w-full text-left flex items-center gap-2 text-xs border border-[var(--border)] px-2 py-1 hover:bg-[var(--panel)] min-w-0"
              onClick={() => { onOpenSession(q.project_id, q.session_id); onClose?.() }}
            >
              <StatusGlyph mark={q.status === 'running' ? STATUS_GLYPH.running : QUEUED_GLYPH} />
              <span className="flex-1 truncate">{q.title}</span>
              <span className="text-[var(--faint)] truncate max-w-[40%]">{q.project}</span>
            </button>
          ))}
        </div>
      </div>

      <div>
        <div className="flex items-center justify-between mb-2">
          <span className="eyebrow">Activity</span>
          <button className="text-[10px] text-[var(--faint)] hover:text-[var(--muted)]"
                  onClick={() => { onNavigate('activity'); onClose?.() }}>View all</button>
        </div>
        {rows.length === 0 && <div className="text-[var(--faint)] text-xs">No actions yet.</div>}
        <ActivityList rows={rows} sessionId={sessionId} />
      </div>
    </aside>
  )
}

function ActivityList({ rows, sessionId }: { rows: ActivityRow[]; sessionId: string | null }) {
  const [showAll, setShowAll] = useState(false)
  const ordered = [...rows].reverse() // newest first
  // "Show all" of a long run is thousands of rows: mounted a page at a time as the rail scrolls.
  const win = useHeadWindow(showAll ? ordered.length : 0, sessionId)
  const shown = showAll ? ordered.slice(0, win.limit) : ordered.slice(0, RECENT)
  return (
    <div className="space-y-1">
      {shown.map((r) => (
        <ActivityRowComponent key={r.id} row={r} sessionId={sessionId} />
      ))}
      {showAll && win.hasMore && <OlderRows sentinelRef={win.sentinelRef} count={ordered.length - win.limit} onMore={win.loadMore} />}
      {ordered.length > RECENT && (
        <button
          className="w-full text-center text-[10px] text-[var(--faint)] hover:text-[var(--muted)] py-1"
          onClick={() => setShowAll((v) => !v)}
        >
          {showAll ? 'Show fewer' : `Show ${ordered.length - RECENT} more`}
        </button>
      )}
    </div>
  )
}
