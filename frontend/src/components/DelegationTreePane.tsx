import { useEffect, useState } from 'react'
import { labelFromPrompt, useSessionState } from '../store/sessionState'
import { useDelegations } from '../store/delegations'
import type { Delegation } from '../lib/api'
import { Icon, type IconName } from './Icon'
import { SpokeLine, ThreadLine, threadKey, useDelegationRows } from './ActionThread'

// Stable empty reference: returning a fresh [] from the selector would change identity
// every render and send zustand's useSyncExternalStore into an infinite update loop.
const EMPTY: Delegation[] = []

const STATUS_ICON: Record<string, { icon: IconName; color: string; label: string }> = {
  done: { icon: 'check', color: 'var(--accent-2)', label: 'done' },
  error: { icon: 'x', color: 'var(--danger)', label: 'failed' },
  stopped: { icon: 'stop', color: 'var(--faint)', label: 'stopped' },
  running: { icon: 'activity', color: 'var(--accent)', label: 'working' },
  // a plan task's sub-agent that finished on its branch and waits its turn to land
  landing: { icon: 'hourglass', color: 'var(--accent-2)', label: 'waiting to land' },
}

/**
 * Inline panel that surfaces the sub-agents (delegations) spawned during a run, so
 * the user can follow along and drill into each sub-agent's tool actions + result.
 * Renders nothing until the session has at least one delegation.
 */
export function DelegationTreePane({ sessionId }: { sessionId: string | null }) {
  const rows = useDelegations((s) => (sessionId ? s.bySession[sessionId] : undefined)) ?? EMPTY
  const load = useDelegations((s) => s.load)
  const [openId, setOpenId] = useState<string | null>(null)
  const [showAll, setShowAll] = useState(false)
  useEffect(() => {
    if (sessionId) load(sessionId)
  }, [sessionId, load])
  if (!sessionId || rows.length === 0) return null
  // Newest first (the store holds them chronologically); show the 5 most recent + a toggle for the rest.
  const ordered = [...rows].reverse()
  const VISIBLE = 5
  const displayed = showAll ? ordered : ordered.slice(0, VISIBLE)
  const hiddenCount = ordered.length - displayed.length
  return (
    <div className="border border-[var(--border)] bg-[var(--panel)] p-3">
      <div className="eyebrow mb-2">
        Sub-agents ({rows.length})
      </div>
      <div className="space-y-1">
        {displayed.map((d) => (
          <DelegationLine key={d.id} d={d} sessionId={sessionId} open={openId === d.id}
                          onToggle={() => setOpenId(openId === d.id ? null : d.id)} />
        ))}
        {ordered.length > VISIBLE && (
          <button
            className="w-full text-left px-2 py-1 text-xs text-[var(--accent)] hover:opacity-80"
            onClick={() => setShowAll((v) => !v)}
          >
            {showAll ? 'Show less' : `Show ${hiddenCount} more`}
          </button>
        )}
      </div>
    </div>
  )
}

function DelegationLine({ d, sessionId, open, onToggle }: {
  d: Delegation; sessionId: string; open: boolean; onToggle: () => void
}) {
  // The list is read once; the conversation's own line for this sub-agent follows it live.
  const liveStatus = useSessionState((st) =>
    st.slices[sessionId]?.messages.find((m) => m.role === 'subagent' && m.refId === d.id)?.status)
  const status = liveStatus || d.status || 'running'
  const mark = STATUS_ICON[status] ?? STATUS_ICON.running
  return (
    <div className={d.parent_delegation_id ? 'ml-5' : ''}>
      <button
        className="w-full text-left px-2 py-1.5 rounded-lg hover:bg-[var(--bg)] flex items-center gap-2"
        aria-expanded={open}
        onClick={onToggle}
      >
        <span className="shrink-0" style={{ color: mark.color }} title={mark.label}>
          <Icon name={mark.icon} size={12} />
        </span>
        <span className="text-sm flex-1 truncate">{d.title || labelFromPrompt(d.task)}</span>
        <span className="text-xs text-[var(--accent)]">{open ? 'close' : 'open'}</span>
      </button>
      {open && <DelegationThread d={d} sessionId={sessionId} running={status === 'running'} />}
    </div>
  )
}

function DelegationThread({ d, sessionId, running }: { d: Delegation; sessionId: string; running: boolean }) {
  const { rows, readError } = useDelegationRows(d.id, sessionId, running)
  return (
    <div className="ml-6 my-1 border-l border-[var(--border)] pl-3 text-xs space-y-1 min-w-0">
      {readError ? (
        <div className="text-[var(--danger)]">This sub-agent's thread could not be read — {readError}.</div>
      ) : rows === undefined ? (
        <div className="text-[var(--faint)]">Opening…</div>
      ) : rows.length === 0 && !d.result ? (
        <div className="text-[var(--faint)]">{running ? 'No steps yet.' : 'Nothing was recorded for this one.'}</div>
      ) : null}
      {rows?.map((r, i) => <ThreadLine key={threadKey(r, i)} row={r} sessionId={sessionId} />)}
      <SpokeLine delegationId={d.id} running={running} sessionId={sessionId} />
      {d.result && (
        <div className="text-[var(--text)] mt-1 whitespace-pre-wrap flex gap-1.5">
          <Icon name="skills" size={12} className="text-[var(--accent)] mt-0.5 shrink-0" />
          <span className="min-w-0">{d.result}</span>
        </div>
      )}
    </div>
  )
}
