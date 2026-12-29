import { useEffect, useMemo, useState, type ReactNode } from 'react'
import { useShallow } from 'zustand/react/shallow'
import { useSessionState, EMPTY_SLICE, type ActivityRow, type Message, type SubagentNow } from '../store/sessionState'
import { describeStep } from '../lib/describeStep'
import { describeStreamingWrite } from '../lib/streamFileWrite'
import { fmtDuration } from '../lib/time'
import { Icon } from './Icon'

// What is working right now, just above the composer (spec 2026-10-16 §2). A background sub-agent's
// only trace used to be one line hundreds of rows up, and the status bar said "running 00:15". This
// is one row per thing that works — the run, and each sub-agent — with what it is doing and for how
// long; a sub-agent's row opens its thread in the drawer above. It is there only while something
// works (or while a thread is open in it), and gone when everything is idle.

export type StripRow = {
  key: string; kind: 'main' | 'subagent'; label: string; now: string
  since?: number; tone?: 'warn'; m?: Message
}

/** The end of a thought, which is where it is now — the last sentence, trimmed to fit a line. */
export function thoughtTail(text: string): string {
  const t = text.replace(/\s+/g, ' ').trim()
  if (!t) return '…'
  const sentences = t.split(/(?<=[.!?])\s+/).filter(Boolean)
  const last = sentences[sentences.length - 1] || t
  return last.length > 80 ? '…' + last.slice(-79) : last
}

/** A sub-agent's playbook in words ("deep research", not the slug) — or nothing, when there is none
 *  or its title already says it ("Code review of the API" under code-review). Matched on whole words:
 *  "review" is not in "Preview the build". The strip and the conversation's row both name it so. */
export function playbookWords(m: Message): string {
  const words = (m.playbook || '').replace(/[-_]+/g, ' ').trim()
  if (!words) return ''
  const esc = words.replace(/[.*+?^${}()|[\]\\]/g, '\\$&')
  const said = new RegExp(`(^|[^\\p{L}\\p{N}])${esc}($|[^\\p{L}\\p{N}])`, 'iu')
  return said.test(m.content) ? '' : words
}

/** A sub-agent as the strip names it: its playbook in words, then its title. */
export function subLabel(m: Message): string {
  const words = playbookWords(m)
  return words ? `${words} · ${m.content}` : m.content
}

const working = (m: Message) => m.role === 'subagent' && (m.status === 'running' || m.status === 'landing')

function subNow(m: Message, now: SubagentNow | undefined, activity: readonly ActivityRow[]): string {
  if (m.status === 'landing') return 'waiting to land'
  if (now?.kind === 'step') {
    const step = activity.find((r) => r.id === now.stepId)
    return step ? describeStep(step) : 'starting a step…'
  }
  if (now?.kind === 'writing') return now.text
  if (now?.kind === 'thinking') return `thinking · ${thoughtTail(now.text)}`
  return 'working…'
}

export function stripRows(input: {
  running: boolean; model: string; runStartedAt: number; heldLine: string | null
  /** when this piece of work began — the status bar's clock; a sub-agent's or a nudge's run start
   *  resets runStartedAt, and the main row's time must not drop back to 0s on each */
  workingSince?: number
  messages: readonly Message[]; activity: readonly ActivityRow[]; draft: string; reasoningDraft: string
  /** When the main run is currently streaming a file write/edit tool call, its one-line status. */
  streamingWriteNow?: string
  subagentNow?: Record<string, SubagentNow>
}): StripRow[] {
  const subs = input.messages.filter(working)
  const rows: StripRow[] = []
  if (input.running) {
    const n = subs.filter((m) => m.status === 'running').length
    // The run's OWN step: a sub-agent's steps are on the same list, tagged with their delegation.
    let step: ActivityRow | undefined
    for (let i = input.activity.length - 1; i >= 0 && !step; i--) {
      const r = input.activity[i]
      if (r.status === 'running' && !r.delegation_id) step = r
    }
    const held = input.heldLine !== null
    const now = held ? input.heldLine!
      : step ? describeStep(step)
      : input.streamingWriteNow ? input.streamingWriteNow
      : input.reasoningDraft ? 'thinking…'
      : input.draft ? 'writing…'
      : n > 0 ? `waiting for ${n} sub-agent${n > 1 ? 's' : ''}`
      : 'waiting for the model…'
    const since = input.workingSince || input.runStartedAt
    rows.push({ key: 'main', kind: 'main', label: input.model || 'Glyph', now,
                ...(since > 0 ? { since } : {}), ...(held ? { tone: 'warn' as const } : {}) })
  }
  for (const m of subs) {
    rows.push({ key: `sub:${m.refId ?? m.id}`, kind: 'subagent', m,
                label: subLabel(m),
                now: subNow(m, m.refId ? input.subagentNow?.[m.refId] : undefined, input.activity),
                ...(m.at != null ? { since: m.at } : {}) })
  }
  return rows
}

function elapsed(now: number, since: number): string {
  const s = Math.max(0, Math.floor((now - since) / 1000))
  return s < 1 ? '0s' : fmtDuration(s * 1000)
}

/** One readout per second for every row's elapsed time — one timer for the strip, not one per row. */
function useNow(on: boolean): number {
  const [now, setNow] = useState(() => Date.now())
  useEffect(() => {
    if (!on) return
    setNow(Date.now())
    const id = setInterval(() => setNow(Date.now()), 1000)
    return () => clearInterval(id)
  }, [on])
  return now
}

export function RunningNow({ sessionId, heldLine = null, openId, onToggle, onMain, children }: {
  sessionId: string | null
  /** what this session's call held at the media gate waits for, or null */
  heldLine?: string | null
  openId: string | null
  onToggle: (refId: string) => void
  onMain: () => void
  /** the open sub-agent's thread, shown in the drawer above the rows */
  children?: ReactNode
}) {
  const s = useSessionState(useShallow((st) => {
    const x = (sessionId ? st.slices[sessionId] : undefined) ?? EMPTY_SLICE
    const lastSw = x.streamingWrites?.length ? [...x.streamingWrites].reverse().find((d) => d.parsed) : undefined
    // Whether it is writing or thinking, not the text: a token must not re-render the strip.
    return { running: x.running, model: x.model, runStartedAt: x.runStartedAt, workingSince: x.workingSince, messages: x.messages,
             activity: x.activity, writing: !!x.draft, thinking: !!x.reasoningDraft,
             streamingWriteNow: lastSw?.parsed ? describeStreamingWrite(lastSw.parsed) : '',
             subagentNow: x.subagentNow }
  }))
  // The sub-agents still at work, found once per change of the conversation — not on every token a
  // sub-agent streams, which is what re-renders the strip (its now-text is that token's thought).
  const stillWorking = useMemo(() => s.messages.filter(working), [s.messages])
  const rows = useMemo(() => stripRows({
    running: s.running, model: s.model, runStartedAt: s.runStartedAt, workingSince: s.workingSince, heldLine, messages: stillWorking,
    activity: s.activity, draft: s.writing ? '.' : '', reasoningDraft: s.thinking ? '.' : '',
    streamingWriteNow: s.streamingWriteNow, subagentNow: s.subagentNow,
  }), [s.running, s.model, s.runStartedAt, s.workingSince, s.activity, s.writing, s.thinking, s.streamingWriteNow, s.subagentNow, stillWorking, heldLine])
  const now = useNow(rows.length > 0)
  const openM = openId ? s.messages.find((m) => m.role === 'subagent' && m.refId === openId) : undefined
  const openLabel = openM ? subLabel(openM) : ''
  useEffect(() => {
    if (!openId) return
    // An Esc another control already answered (the composer's slash menu, the palette — they call
    // preventDefault) is not also a request to close the drawer; nor is one meant for a modal dialog
    // on top (ConfirmDialog listens on window too, and was registered after this listener).
    const onKey = (e: KeyboardEvent) => {
      if (e.key !== 'Escape' || e.defaultPrevented) return
      if (document.querySelector('[role="dialog"][aria-modal="true"]')) return
      onToggle(openId)
    }
    window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
  }, [openId, onToggle])
  if (rows.length === 0 && !openId) return null
  return (
    // Bounded, and the first thing to give way: an expanded thread grew it to 471 px, and the panes
    // above the composer then pushed the status bar into it. The drawer scrolls inside the cap; the
    // rows keep their place below it.
    <div data-running-now="" className="mx-3 mb-2 max-h-[40vh] min-h-0 flex flex-col border border-[var(--border-soft)] bg-[var(--panel)]">
      {openId && children && !rows.some((r) => r.m?.refId === openId) && (
        // Its sub-agent has finished, so it has no row any more: the drawer says whose thread it is,
        // and closes from here — not only from a key nobody is told about.
        <div data-drawer-head="" className="shrink-0 flex items-center gap-2.5 px-2.5 py-1.5 text-[12px] border-b border-[var(--border)]">
          <span className="prose-face min-w-0 flex-1 truncate text-[13px] text-[var(--text)]">{openLabel}</span>
          <button type="button" aria-label="Close its thread" title="Close its thread (Esc)"
                  onClick={() => onToggle(openId)} className="shrink-0 text-[var(--faint)] hover:text-[var(--text)]">
            <Icon name="x" size={13} />
          </button>
        </div>
      )}
      {openId && children && (
        <div data-thread-drawer="" className="flex-1 min-h-0 overflow-y-auto border-b border-[var(--border)] p-2">
          {children}
        </div>
      )}
      {/* Many sub-agents at once scroll here rather than pushing past the strip's cap. */}
      <div className="shrink-0 max-h-[20vh] overflow-y-auto">
      {rows.map((r) => {
        const refId = r.m?.refId
        const open = !!refId && refId === openId
        return (
          <button key={r.key} type="button" data-strip-row={r.kind}
                  aria-expanded={r.kind === 'subagent' ? open : undefined}
                  title={r.kind === 'subagent' ? (open ? 'Close its thread' : 'Open its thread') : 'Go to the newest message'}
                  onClick={() => (r.kind === 'main' ? onMain() : refId && onToggle(refId))}
                  className={`w-full flex items-center gap-2.5 px-2.5 py-1.5 text-left text-[12px] min-w-0 border-b border-[var(--border)] last:border-b-0 hover:bg-[var(--accent-soft)] ${open ? 'bg-[var(--accent-soft)]' : ''}`}>
            <span aria-hidden="true" className="h-2 w-2 shrink-0 rounded-full"
                  style={{ background: r.kind === 'main' ? 'var(--accent)' : 'var(--purple)' }} />
            <span className="prose-face shrink-0 max-w-[45%] truncate text-[13px] text-[var(--text)]">{r.label}</span>
            <span className="sys flex-1 min-w-0 truncate" style={{ color: r.tone === 'warn' ? 'var(--warn)' : 'var(--faint)' }}>
              {r.now}
            </span>
            {r.since != null && (
              <span data-elapsed="" className="sys shrink-0 text-[var(--faint)]">
                {elapsed(now, r.since)}
              </span>
            )}
          </button>
        )
      })}
      </div>
    </div>
  )
}
