import type { Ref } from 'react'
import { useSessionState, EMPTY_SLICE } from '../store/sessionState'
import { ActivityRow } from './ActivityRow'
import { EmptyState } from './EmptyState'
import { useHeadWindow } from '../lib/useWindowedRows'

export function ActivityPanel({ sessionId }: { sessionId: string | null }) {
  // The activity list only — the slice around it changes on every streamed token.
  const rows = useSessionState((s) => ((sessionId ? s.slices[sessionId] : undefined) ?? EMPTY_SLICE).activity)
  const ordered = [...rows].reverse() // newest first, full history (no 5-cap)
  // Mounted a page at a time: the next (older) page when the person scrolls down to it.
  const win = useHeadWindow(ordered.length, sessionId)
  return (
    <main className="flex-1 overflow-y-auto p-6">
      <h1 className="eyebrow mb-4">Activity</h1>
      {ordered.length === 0 && (
        <EmptyState title="No actions yet"
          hint="Every tool call in this session shows up here as it happens." />
      )}
      <div className="space-y-1 max-w-2xl">
        {ordered.slice(0, win.limit).map((r) => <ActivityRow key={r.id} row={r} sessionId={sessionId} />)}
        {win.hasMore && <OlderRows sentinelRef={win.sentinelRef} count={ordered.length - win.limit} onMore={win.loadMore} />}
      </div>
    </main>
  )
}

/** The end of a paged activity list: scrolling to it loads the next page; the button does the same
 *  for a keyboard, and for an engine without IntersectionObserver. */
export function OlderRows({ sentinelRef, count, onMore }: {
  sentinelRef: Ref<HTMLDivElement>; count: number; onMore: () => void }) {
  return (
    <div ref={sentinelRef} data-older-sentinel="" className="flex justify-center py-1">
      <button type="button" onClick={onMore} className="text-[10px] text-[var(--faint)] hover:text-[var(--muted)]">
        {count.toLocaleString('en')} older — show more
      </button>
    </div>
  )
}
