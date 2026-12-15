import { useEffect, useMemo, useState } from 'react'
import { useSessionState } from '../store/sessionState'
import { ActionDetail } from './ToolAction'
import { useBlueprint } from '../store/blueprint'
import { flattenTree } from '../lib/blueprintTree'
import { planProgress } from '../lib/planProgress'
import { planBoxState } from '../lib/status'
import { PlanBox, PlanProgressBar } from './PlanBox'
import { lazyPanel } from './LazyPanel'
import { RunningAtOnce } from './RunningAtOnce'

// Shown only once a run writes files, so it is a chunk of its own (redesign A3 Task 2).
const IdeCockpit = lazyPanel(() => import('./IdeCockpit').then((m) => m.IdeCockpit), { fill: false })

// ── Phase colour mapping (tokens only, no inline hex) ────────────────────────

type PhaseTone = 'decompose' | 'execute' | 'verify' | 'escalate' | 'blocked' | 'done'

function phaseStyle(phase: string): { bg: string; text: string } {
  switch (phase) {
    case 'decompose':
    case 'execute':
      return { bg: 'var(--accent-soft)', text: 'var(--accent)' }
    case 'verify':
      return { bg: 'var(--warning-bg)', text: 'var(--warning)' }
    case 'escalate':
    case 'blocked':
      return { bg: 'var(--danger-bg)', text: 'var(--danger)' }
    case 'done':
      return { bg: 'var(--success-bg)', text: 'var(--success)' }
    default:
      return { bg: 'var(--accent-soft)', text: 'var(--accent)' }
  }
}

function phaseLabel(phase: string): string {
  switch (phase) {
    case 'decompose': return 'breaking down'
    case 'execute':   return 'executing'
    case 'verify':    return 'verifying'
    case 'escalate':  return 'escalating'
    case 'blocked':   return 'blocked'
    case 'done':      return 'done'
    default:          return phase
  }
}

// ── Pulsing dot ────────────────────────────────────────────────────────────────

// A square (spec §1.3: radius 0) that pulses by class — `g-pulse`, whose loop the person's motion
// setting stops centrally — while a run is live, and sits still otherwise.
function PulseDot({ size = 8, pulse = true }: { size?: number; pulse?: boolean }) {
  return (
    <span
      aria-hidden="true"
      data-pulse={pulse ? 'true' : 'false'}
      className={`inline-block shrink-0 bg-[var(--accent)] ${pulse ? 'g-pulse' : ''}`}
      style={{ width: size, height: size }}
    />
  )
}

// ── Phase badge pill ──────────────────────────────────────────────────────────

function PhaseBadge({ phase }: { phase: string }) {
  const s = phaseStyle(phase)
  return (
    <span
      style={{
        background: s.bg,
        color: s.text,
        fontSize: 9.5,
        textTransform: 'uppercase',
        letterSpacing: '0.08em',
        padding: '2px 8px',
        fontWeight: 600,
        lineHeight: 1,
        whiteSpace: 'nowrap',
      }}
    >
      {phaseLabel(phase)}
    </span>
  )
}

// ── Tool chip ─────────────────────────────────────────────────────────────────

function ToolChip({ tool, status, ms, summary, open, onToggle }: {
  tool: string; status: string; ms?: number; summary?: string; open?: boolean; onToggle?: () => void
}) {
  const isDone  = status === 'done'
  const isError = status === 'error'
  const isStopped = status === 'stopped'
  const icon    = isDone ? '✓' : isError ? '✗' : isStopped ? '■' : '⏳'
  const chipStyle: { bg: string; border: string; text: string } = isDone
    ? { bg: 'var(--success-bg)',  border: 'var(--success-border)', text: 'var(--success)' }
    : isError
    ? { bg: 'var(--danger-bg)',   border: 'var(--danger-border)',  text: 'var(--danger)' }
    : isStopped
    ? { bg: 'var(--panel)',       border: 'var(--border-soft)',    text: 'var(--faint)' }
    : { bg: 'var(--accent-soft)', border: 'var(--border-soft)',    text: 'var(--accent)' }

  return (
    <button
      type="button"
      title={summary}
      aria-expanded={onToggle ? !!open : undefined}
      disabled={!onToggle}
      onClick={onToggle}
      style={{
        display: 'inline-flex',
        alignItems: 'center',
        alignSelf: 'flex-start',
        gap: 5,
        background: chipStyle.bg,
        border: `1px solid ${chipStyle.border}`,
        padding: '2px 8px',
        fontSize: 10.5,
        color: chipStyle.text,
        marginRight: 4,
        marginBottom: 4,
        fontFamily: 'ui-monospace, Menlo, monospace',
        cursor: onToggle ? 'pointer' : 'default',
      }}
    >
      {icon} {tool}{ms != null ? ` · ${ms}ms` : ''}{onToggle ? (open ? ' ▾' : ' ▸') : ''}
    </button>
  )
}

/** The chip you opened, shown on its own once newer steps have pushed it out of the recent three. */
function PinnedChip({ sessionId, openTool, setOpenTool, hidden }: {
  sessionId: string; openTool: string | null; setOpenTool: (id: string | null) => void; hidden?: boolean
}) {
  const entry = useSessionState((s) => (openTool
    ? s.get(sessionId).cockpitLog.find((e) => e.kind === 'tool' && e.id === openTool) : undefined))
  if (!entry || entry.kind !== 'tool' || hidden) return null
  return <ToolChip tool={entry.tool} status={entry.status} ms={entry.ms} summary={entry.summary}
                   open onToggle={() => setOpenTool(null)} />
}

/** A chip's action, opened: the same view as everywhere else, read from the session's activity. */
function ChipDetail({ sessionId, id }: { sessionId: string; id: string }) {
  const row = useSessionState((s) => s.get(sessionId).activity.find((r) => r.id === id))
  const action = useMemo(() => (row ? {
    id: row.id, tool: row.tool, args: row.args, result: row.result, status: row.status,
    summary: row.summary, ms: row.ms, hasShot: row.hasShot, hasVideo: row.hasVideo,
  } : null), [row])
  if (!action) return <div style={{ color: 'var(--faint)', fontSize: 11 }}>This step is no longer in this tab's activity.</div>
  return (
    <div style={{ background: 'var(--bg)', border: '1px solid var(--border-soft)', padding: '6px 8px', marginBottom: 8, minWidth: 0 }}>
      <ActionDetail action={action} sessionId={sessionId} />
    </div>
  )
}

// ── Left pane: the plan rail ─────────────────────────────────────────────────

/**
 * The artboard's plan rail: `PLAN · d/n` (lib/planProgress — the tasks, as the Plan tab and its Run
 * step count them), a progress bar that fills by transform, and every task as a row led by its pixel
 * box. The row the run is on is framed. Milestones keep their place in the tree, indented.
 */
function PlanRail({ currentNodeId, running }: { currentNodeId: string | null; running: boolean }) {
  const nodes = useBlueprint((s) => s.nodes)
  const rows  = flattenTree(nodes)
  const { done, total } = planProgress(nodes)

  return (
    <div data-plan-rail="" className="flex flex-col gap-2 min-w-0">
      <div className="flex items-center justify-between gap-2">
        <span className="eyebrow">{total > 0 ? `Plan · ${done}/${total}` : 'Plan'}</span>
        <span data-rail-state="" className="eyebrow">{running ? 'live' : 'idle'}</span>
      </div>
      <PlanProgressBar done={done} total={total} />
      {rows.length === 0 ? (
        <div className="text-[11px] text-[var(--faint)]">No plan yet</div>
      ) : (
        <div className="flex flex-col gap-0.5 text-[11.5px]">
          {rows.map(({ node, depth }) => {
            const leaf = node.children.length === 0
            const state = planBoxState(node.status, { current: node.id === currentNodeId, running, leaf })
            const framed = leaf && (state === 'running' || state === 'in_progress')
            const tone = framed ? 'text-[var(--text)]'
              : state === 'todo' ? 'text-[var(--faint)]' : 'text-[var(--muted)]'
            return (
              <div
                key={node.id}
                data-plan-row={node.id}
                data-state={state}
                className={`g-row flex items-center gap-2 py-[3px] pr-1 border min-w-0 ${framed ? 'border-[var(--border-soft)]' : 'border-transparent'} ${tone}`}
                style={{ paddingLeft: 4 + depth * 12 }}
              >
                <PlanBox state={state} />
                <span className="truncate min-w-0" title={node.title}>{node.title}</span>
              </div>
            )
          })}
        </div>
      )}
    </div>
  )
}

// ── Right pane: live console ──────────────────────────────────────────────────

function LiveConsole({ sessionId, running, openTool, setOpenTool }: {
  sessionId: string; running: boolean; openTool: string | null; setOpenTool: (id: string | null) => void
}) {
  const currentActivity = useSessionState((s) => s.get(sessionId).currentActivity)
  const cockpitLog      = useSessionState((s) => s.get(sessionId).cockpitLog)
  const reasoningDraft  = useSessionState((s) => s.get(sessionId).reasoningDraft)
  const draft           = useSessionState((s) => s.get(sessionId).draft)

  // The live "thinking" text mirrors EXACTLY what the Samtale tab shows: the streaming reasoning (or
  // the assistant draft). Using the same slice fields means the cockpit reflects ANY agent activity —
  // scoping, planning, decomposition, leaf execution — not just the execute_plan phases that emit
  // activity_phase. (A plan/scoping run streams reasoning_token but no activity_phase, which is why the
  // old cockpit, gated on activity_phase, sat empty while the chat filled up.)
  let liveText = running ? (reasoningDraft || draft) : ''
  if (!liveText) {
    const textEntries = cockpitLog.filter((e) => e.kind === 'reasoning' || e.kind === 'assistant')
    const last = textEntries[textEntries.length - 1]
    liveText = last && 'text' in last ? last.text : ''
  }
  const thinking = liveText.split('\n').slice(-10).join('\n').trim()
  const recentTools = cockpitLog.filter((e) => e.kind === 'tool').slice(-3)
  const noActivityHint = running ? 'Waiting for output…' : 'No activity yet — run the plan to see live progress.'

  return (
    <div style={{ padding: '12px 14px', minWidth: 0, overflowY: 'auto' }}>
      {/* Section label */}
      <div style={{ fontSize: 9.5, textTransform: 'uppercase', letterSpacing: '0.1em', color: 'var(--faint)', marginBottom: 7 }}>
        {running ? 'Live' : 'Last run'}
      </div>

      {/* Headline: the execute_plan phase if we have one, else a generic working/idle state */}
      {currentActivity ? (
        <>
          <div style={{ display: 'flex', alignItems: 'center', gap: 9, fontWeight: 650, fontSize: 13.5, marginBottom: 3, flexWrap: 'wrap' }}>
            <PulseDot size={8} pulse={running} />
            <span style={{ color: 'var(--text)' }}>{currentActivity.title}</span>
            <RunningAtOnce sessionId={sessionId} />
            <PhaseBadge phase={currentActivity.phase} />
          </div>
          <div style={{ color: 'var(--faint)', fontSize: 11, marginBottom: 9 }}>
            {phaseLabel(currentActivity.phase)} · {currentActivity.model}
          </div>
        </>
      ) : running ? (
        <div style={{ display: 'flex', alignItems: 'center', gap: 9, fontWeight: 650, fontSize: 13.5, marginBottom: 9 }}>
          <PulseDot size={8} pulse />
          <span style={{ color: 'var(--text)' }}>Agent working…</span>
        </div>
      ) : null}

      {/* Recent tool chips (when execute_plan is running tools) */}
      {recentTools.length > 0 && (
        <div style={{ display: 'flex', flexDirection: 'column', gap: 4, marginBottom: 8 }}>
          {/* The one you opened stays while newer steps push it out of the last three. */}
          <PinnedChip sessionId={sessionId} openTool={openTool} setOpenTool={setOpenTool}
                      hidden={recentTools.some((t) => t.id === openTool)} />
          {recentTools.map((t) => (
            <ToolChip key={t.logId} tool={t.tool} status={t.status} ms={t.ms} summary={t.summary}
                      open={openTool === t.id} onToggle={() => setOpenTool(openTool === t.id ? null : t.id)} />
          ))}
        </div>
      )}
      {openTool && <ChipDetail sessionId={sessionId} id={openTool} />}

      {/* Live thinking text — last few lines + shimmer, same treatment as the Samtale tab */}
      {thinking ? (
        // Fixed ~5-line window anchored to the bottom (justify-end + overflow hidden) so only the
        // latest lines show — no manual scrolling, like the Samtale tab's thinking window.
        <div style={{ maxHeight: 168, overflow: 'hidden', display: 'flex', flexDirection: 'column', justifyContent: 'flex-end', background: 'var(--bg)', border: '1px solid var(--border-soft)', padding: '9px 11px' }}>
          <div style={{ fontFamily: 'ui-monospace, Menlo, monospace', fontSize: 11, lineHeight: 1.6, whiteSpace: 'pre-wrap', wordBreak: 'break-word' }}>
            {/* shimmer makes the text transparent + glides a gradient across it → must NOT set color here */}
            <span className={running ? 'glyph-shimmer' : undefined} style={running ? undefined : { color: 'var(--faint)' }}>
              {thinking}
            </span>
            {running && <span className="g-cursor" aria-hidden="true" style={{ color: 'var(--accent)' }} />}
          </div>
        </div>
      ) : (
        <div style={{ color: 'var(--faint)', fontSize: 11 }}>{noActivityHint}</div>
      )}
    </div>
  )
}

// ── Main PlanCockpit export ───────────────────────────────────────────────────

/**
 * Two-column live view shown at the top of the Plan tab.
 * Visible whenever a plan exists (nodes.length > 0) OR a run is active.
 * Hidden only when not running AND no plan exists.
 */
export function PlanCockpit({
  sessionId,
  sessionRunning,
}: {
  sessionId: string
  sessionRunning: boolean
}) {
  const currentActivity = useSessionState((s) => s.get(sessionId).currentActivity)
  const loopProgress    = useSessionState((s) => s.get(sessionId).loopProgress)
  const files           = useSessionState((s) => s.get(sessionId).files)
  const nodes = useBlueprint((s) => s.nodes)
  const hasPlan = nodes.length > 0
  // Held here, not in the console: the console is swapped for the file view at the first write, and
  // a step you had opened closed with it. It closes by itself only when the step leaves the log (a
  // new run starts one), so an action from a finished run is never shown under "Live".
  const [openTool, setOpenTool] = useState<string | null>(null)
  const openInLog = useSessionState((s) => (openTool
    ? s.get(sessionId).cockpitLog.some((e) => e.kind === 'tool' && e.id === openTool) : false))
  useEffect(() => { if (openTool && !openInLog) setOpenTool(null) }, [openTool, openInLog])

  if (!sessionRunning && !hasPlan) return null

  const loopStopped = loopProgress != null && loopProgress.count >= loopProgress.limit

  return (
    <>
      <div
        style={{
          background: 'var(--panel)',
          border: sessionRunning ? '1px solid var(--accent)' : '1px solid var(--border)',
          borderLeft: '3px solid var(--accent)',
          overflow: 'hidden',
          flexShrink: 0,
          margin: '12px 16px',
        }}
      >
        {/* Header strip — makes the cockpit unmistakable even when idle */}
        <div
          style={{
            display: 'flex',
            alignItems: 'center',
            gap: 8,
            padding: '10px 14px',
            borderBottom: '1px solid var(--border-soft)',
            background: 'var(--accent-soft)',
          }}
        >
          <PulseDot size={8} pulse={sessionRunning} />
          <span
            style={{
              fontWeight: 700,
              fontSize: 12.5,
              textTransform: 'uppercase',
              letterSpacing: '0.08em',
              color: 'var(--accent)',
            }}
          >
            {sessionRunning ? '⚡ Live · agent working' : '⚡ Cockpit · plan activity'}
          </span>
          {loopProgress && loopProgress.count > 0 && (
            <span
              data-testid="loop-chip"
              style={{
                marginLeft: 8,
                background: loopStopped ? 'var(--danger-bg)' : 'var(--warning-bg)',
                color: loopStopped ? 'var(--danger)' : 'var(--warning)',
                fontSize: 11,
                fontWeight: 600,
                padding: '2px 9px',
                whiteSpace: 'nowrap',
              }}
            >
              {loopStopped
                ? `⛔ Stopped (loop)`
                : `⚠ Possible loop — ${loopProgress.count}/${loopProgress.limit}`}
            </span>
          )}
          {!sessionRunning && (
            <span style={{ marginLeft: 'auto', fontSize: 11, color: 'var(--faint)' }}>
              ▶ Run the plan to watch it work live
            </span>
          )}
        </div>

        {/* Two-column grid */}
        <div
          style={{
            display: 'grid',
            gridTemplateColumns: '220px 1fr',
            // Scale with the window so the live console has room when the agent gets going,
            // but stay bounded (each pane scrolls) so the cockpit never dominates the view.
            minHeight: 280,
            maxHeight: 'min(52vh, 540px)',
          }}
        >
          {/* LEFT — task tree */}
          <div
            style={{
              padding: '12px 14px',
              borderRight: '1px solid var(--border-soft)',
              overflowY: 'auto',
            }}
          >
            <PlanRail currentNodeId={currentActivity?.node_id ?? null} running={sessionRunning} />
          </div>

          {/* RIGHT — IDE cockpit when files are streaming, else the live console (fallback) */}
          {/* The file view keeps its place whether a chip is open or not: swapping the element under
              it remounted it, and the file you had picked went back to the one being written. */}
          {files.length > 0
            ? (
              <div style={{ display: 'flex', flexDirection: 'column', minWidth: 0, minHeight: 0, overflowY: 'auto' }}>
                {openTool && (
                  <div style={{ padding: '10px 14px 0', minWidth: 0 }}>
                    <PinnedChip sessionId={sessionId} openTool={openTool} setOpenTool={setOpenTool} />
                    <ChipDetail sessionId={sessionId} id={openTool} />
                  </div>
                )}
                <IdeCockpit sessionId={sessionId} running={sessionRunning} />
              </div>
            )
            : <LiveConsole sessionId={sessionId} running={sessionRunning} openTool={openTool} setOpenTool={setOpenTool} />}
        </div>
      </div>
    </>
  )
}
