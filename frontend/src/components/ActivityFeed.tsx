import { useEffect, useRef } from 'react'
import type { AutopilotLogLine } from '../lib/api'

// A small live narration feed — used wherever the LLM runs OUTSIDE a session (an integration scan,
// for instance) so the user always sees what it's doing. Auto-scrolls to the newest line.
export function ActivityFeed({ title, lines, live }: { title: string; lines: AutopilotLogLine[]; live: boolean }) {
  const endRef = useRef<HTMLDivElement | null>(null)
  useEffect(() => { endRef.current?.scrollIntoView?.({ block: 'nearest' }) }, [lines.length])
  return (
    <div className="mx-4 mt-2 mb-1 rounded" style={{ background: 'var(--panel)', border: '1px solid var(--border-soft)' }}>
      <div className="px-3 py-1.5 flex items-center gap-2 eyebrow border-b border-[var(--border-soft)]">
        <span>{title}</span>
        {live && <span className="g-pulse inline-block w-1.5 h-1.5" style={{ background: 'var(--accent)' }} />}
      </div>
      <div className="max-h-56 overflow-auto p-2 space-y-0.5 font-mono text-[11px] leading-relaxed">
        {lines.length === 0 && live && <div style={{ color: 'var(--faint)' }}>Starting…</div>}
        {lines.map((l, i) => (
          <div key={i} className="flex items-baseline gap-2">
            <span className="shrink-0 text-[10px]" style={{ color: 'var(--faint)' }}>
              {new Date(l.t * 1000).toLocaleTimeString()}
            </span>
            {/* 'refused' is its own colour: a write the agent asked for and did not get is neither
                progress nor a failure of the run, and a diagnostic run has no permission gate —
                the feed IS how the user sees what it was not allowed to do. */}
            <span className="flex-1 break-words" style={{ color: l.kind === 'error' ? 'var(--danger, var(--accent))' : l.kind === 'success' ? 'var(--success, var(--accent))' : l.kind === 'refused' ? 'var(--warn, var(--accent))' : 'var(--text)' }}>
              {l.text}
            </span>
          </div>
        ))}
        <div ref={endRef} />
      </div>
    </div>
  )
}
