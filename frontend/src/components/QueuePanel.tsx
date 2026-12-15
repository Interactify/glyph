import { useEffect, useState } from 'react'
import { renderingText } from '../lib/mediaWait'
import { useQueue } from '../store/queue'
import { useLlmQueue } from '../store/llmQueue'
import { Card, Pill, SectionHeader } from './ui'
import { EmptyState } from './EmptyState'
import { StatusGlyph } from './StatusGlyph'
import { STATUS_GLYPH, QUEUED_GLYPH } from '../lib/status'
import { useSettings } from '../store/settings'
import { serverRows } from '../lib/modelServers'

// Compact queue for the top of the sidebar — always-visible run order + pause/resume. Hidden when the
// queue is empty so it never clutters the sidebar; the full Queue view remains available.
export function QueueMini({ onOpenSession }: { onOpenSession: (pid: string, sid: string) => void }) {
  const { items, paused, pause, resume } = useQueue()
  if (items.length === 0) return null
  const pending = items.filter((i) => i.status !== 'running')
  return (
    <div className="mb-3 border border-[var(--border)] bg-[var(--panel)] p-2">
      <div className="flex items-center justify-between mb-1">
        <span className="eyebrow">Queue</span>
        <button className="text-[10px] text-[var(--accent)] hover:opacity-80"
                onClick={() => (paused ? resume() : pause())}>
          {paused ? 'Resume' : 'Pause'}
        </button>
      </div>
      <div className="space-y-0.5 max-h-44 overflow-y-auto">
        {items.map((it) => (
          <button key={it.item_id ?? it.session_id}
                  className="g-row w-full flex items-center gap-1.5 text-xs px-1 py-0.5 hover:bg-[var(--bg)] text-left"
                  onClick={() => onOpenSession(it.project_id, it.session_id)}>
            <StatusGlyph mark={it.status === 'running' ? STATUS_GLYPH.running : QUEUED_GLYPH} className="w-3 text-center" />
            <span className="flex-1 truncate">{it.title}</span>
            {it.label && it.label !== 'chat' && <span className="text-[10px] text-[var(--faint)]">{it.label}</span>}
          </button>
        ))}
      </div>
      {paused && <div className="text-[10px] text-[var(--faint)] mt-1">Paused — {pending.length} waiting</div>}
    </div>
  )
}

// Format an elapsed millisecond span compactly: "0.4s" under a minute, "1m 05s" past it.
function fmtElapsed(ms: number): string {
  const s = Math.max(0, ms) / 1000
  if (s < 60) return `${s.toFixed(1)}s`
  const m = Math.floor(s / 60)
  return `${m}m ${String(Math.floor(s % 60)).padStart(2, '0')}s`
}

// Live model-call list — the running/queued LLM calls, re-derived every second so the timers tick.
function ModelCalls() {
  const calls = useLlmQueue((s) => s.calls)
  // A 1Hz clock so elapsed timers advance; recomputed from `since` (epoch seconds) each tick.
  const [now, setNow] = useState(() => Date.now())
  useEffect(() => {
    const t = setInterval(() => setNow(Date.now()), 1000)
    return () => clearInterval(t)
  }, [])
  const settings = useSettings((s) => s.settings)
  const servers = serverRows(settings)
  // A call made before servers had ids carries none: it waits on the primary.
  const serverName = (id?: string) => (servers.find((x) => x.id === (id || servers[0].id))?.name ?? id ?? '')
  const running = calls.filter((c) => c.state === 'running').length
  return (
    <section className="max-w-2xl">
      <div className="flex items-center gap-2 mb-2">
        <SectionHeader>Model calls</SectionHeader>
        {calls.length > 0 && (
          <span className="text-[10px] text-[var(--faint)]">
            {running} running · {calls.length - running} queued
          </span>
        )}
      </div>
      {calls.length === 0 ? (
        <div className="text-[var(--faint)] text-sm">No model calls in flight.</div>
      ) : (
        <Card className="divide-y divide-[var(--border-soft)]">
          {calls.map((c) => {
            const isRunning = c.state === 'running'
            // Prefer the live wall-clock elapsed (from `since`); fall back to the server's elapsed_ms.
            const elapsedMs = c.since ? now - c.since * 1000 : c.elapsed_ms
            return (
              <div key={c.id} className="flex items-center gap-2 px-3 py-2 text-sm">
                {isRunning ? (
                  <span className="h-2 w-2 shrink-0 rounded-full bg-[var(--success)]" aria-hidden />
                ) : (
                  <span className="h-2 w-2 shrink-0 rounded-full bg-[var(--faint)]" aria-hidden />
                )}
                <span className="flex-1 truncate font-mono text-xs">{c.model}</span>
                {c.state === 'waiting_media' ? (
                  // Held back by Glyph, not by the model: an image or a video is rendering on this
                  // server and would otherwise be starved or starve this call.
                  <span className="text-xs text-[var(--warn)] text-right">
                    {renderingText(c.kind, serverName(c.server))}
                  </span>
                ) : (
                  <Pill active={isRunning} className="pointer-events-none">
                    {isRunning ? 'Running' : 'Queued'}
                  </Pill>
                )}
                <span className="w-16 text-right tabular-nums text-xs text-[var(--faint)]">
                  {fmtElapsed(elapsedMs)}
                </span>
              </div>
            )
          })}
        </Card>
      )}
    </section>
  )
}

export function QueuePanel({ onOpenSession }: { onOpenSession: (pid: string, sid: string) => void }) {
  const { items, paused, pause, resume, move, remove } = useQueue()
  const loadLlmQueue = useLlmQueue((s) => s.load)
  useEffect(() => { loadLlmQueue() }, [loadLlmQueue])
  const runningFirst = items.length > 0 && items[0].status === 'running'
  const pending = items.filter((i) => i.status !== 'running')
  return (
    <main className="flex-1 overflow-y-auto p-6">
      <div className="flex items-center gap-3 mb-4">
        <h1 className="eyebrow">Queue</h1>
        <button className="text-sm rounded px-3 py-1 bg-[var(--accent-soft)] text-[var(--accent)]"
                onClick={() => (paused ? resume() : pause())}>
          {paused ? 'Resume' : 'Pause'}
        </button>
        <span className="text-xs text-[var(--faint)]">
          {paused ? `Paused — ${pending.length} waiting` : 'Running'}
        </span>
      </div>
      {items.length === 0 && (
          <EmptyState title="The queue is empty"
            hint="Tasks wait here when the employee is busy — they run one at a time, in order." />
        )}
      <div className="space-y-1 max-w-2xl">
        {items.map((it, idx) => {
          const isRunning = it.status === 'running'
          const firstPendingIdx = runningFirst ? 1 : 0
          return (
            <div key={it.item_id ?? it.session_id} data-queue-row=""
                 className="g-row flex items-center gap-2 text-sm border border-[var(--border)] bg-[var(--panel)] px-3 py-1.5">
              {isRunning
                ? <StatusGlyph mark={STATUS_GLYPH.running} className="text-xs w-4 text-center" />
                : <span className="sys text-xs w-4 text-center text-[var(--faint)]">{idx + 1}</span>}
              <button className="flex-1 text-left truncate hover:underline"
                      onClick={() => onOpenSession(it.project_id, it.session_id)}>{it.title}</button>
              {it.label && <span data-queue-label="" className="sys text-xs text-[var(--faint)]">{it.label}</span>}
              <span className="text-xs text-[var(--faint)] truncate max-w-[30%]">{it.project}</span>
              {!isRunning && (
                <span className="flex gap-1">
                  <button className="text-[var(--faint)] hover:text-[var(--text)] disabled:opacity-30"
                          disabled={idx <= firstPendingIdx}
                          onClick={() => move(it.session_id, 'up')}>↑</button>
                  <button className="text-[var(--faint)] hover:text-[var(--text)] disabled:opacity-30"
                          disabled={idx >= items.length - 1}
                          onClick={() => move(it.session_id, 'down')}>↓</button>
                  <button className="text-[var(--faint)] hover:text-[var(--danger)]" title="Remove from queue"
                          onClick={() => remove(it.session_id, it.item_id)}>✕</button>
                </span>
              )}
            </div>
          )
        })}
      </div>
      <div className="mt-8">
        <ModelCalls />
      </div>
    </main>
  )
}
