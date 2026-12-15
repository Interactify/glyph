// The status marks every row leads with (redesign A2). Colours are semantic tokens, as classes: they
// are static per status. The icon-based STATUS_MARK this file used to hold went with its last reader
// (the sidebar and the activity rail now lead with these glyphs, as the conversation does).

/**
 * The conversation's status glyphs (redesign A2, the Terminal Night artboard): one character a row
 * leads with. A row that replaces a transcript must not lie, so the mapping is total and strict —
 * ✓ is `done` and nothing else; a failed call is ✗; a running one is never ✓; a step the run ended
 * under (`stopped`) is neither, because it neither finished nor failed. `label` is what a screen
 * reader hears instead of the glyph. Classes, not styles: they are static per status.
 */
export const STATUS_GLYPH: Record<'running' | 'done' | 'error' | 'stopped', { glyph: string; label: string; cls: string }> = {
  running: { glyph: '■', label: 'running', cls: 'text-[var(--accent)] g-blink' },
  done: { glyph: '✓', label: 'done', cls: 'text-[var(--success)]' },
  error: { glyph: '✗', label: 'failed', cls: 'text-[var(--danger)]' },
  stopped: { glyph: '■', label: 'stopped', cls: 'text-[var(--faint)]' },
}

/** A plan task's sub-agent that finished on its own branch and waits its turn to land. */
export const LANDING_GLYPH = { glyph: '▪', label: 'waiting to land', cls: 'text-[var(--accent-2)]' }

/** A queue entry still waiting its turn — not running, and nothing finished. */
export const QUEUED_GLYPH = { glyph: '·', label: 'queued', cls: 'text-[var(--faint)]' }

/** A call that has not begun — a background sub-agent waiting for writers or a slot. Never the
 *  running mark: until it begins, nothing is being done. */
export const WAITING_GLYPH = { glyph: '·', label: 'waiting', cls: 'text-[var(--faint)]' }

/**
 * A sidebar session row's mark (redesign A2 Task 3). Read off the session's own `status` — the same
 * field the sidebar always showed, written by the server's `session_status` — and nothing else, so
 * the row says what the server says. `running` is the equalizer (`eq`), drawn by the row; every other
 * status is one character. "Needs you" is NOT a status: it is decided by an actual pending prompt
 * (store/needsYou.ts) and drawn by the row on top of this. A status the map does not know reads as
 * idle — never as done.
 */
export const SESSION_MARK: Record<string, { glyph: string; label: string; cls: string }> = {
  running: { glyph: '', label: 'running', cls: 'text-[var(--accent)]' },
  done: { glyph: '✓', label: 'done', cls: 'text-[var(--success)]' },
  error: { glyph: '✗', label: 'failed', cls: 'text-[var(--danger)]' },
  queued: { glyph: '…', label: 'queued', cls: 'text-[var(--faint)]' },
  stopped: { glyph: '■', label: 'stopped', cls: 'text-[var(--faint)]' },
  // A plan that stopped on a task; its decision card (when there is one) is what makes it "needs you".
  blocked: { glyph: '!', label: 'blocked', cls: 'text-[var(--danger)]' },
  paused: { glyph: '‖', label: 'paused', cls: 'text-[var(--faint)]' },
  halted: { glyph: '‖', label: 'halted', cls: 'text-[var(--faint)]' },
  idle: { glyph: '·', label: 'idle', cls: 'text-[var(--faint)]' },
}

/** Needs you: an actual prompt waiting on the person. */
export const NEEDS_YOU_MARK = { glyph: '◆', label: 'needs you', cls: 'text-[var(--warn)] g-pulse' }

/**
 * A plan task's pixel box (the artboard's plan rail): ■ done in success, ■ running in the accent —
 * blinking only on the task the run is on — □ to do in faint, and ■ blocked in danger. A task whose
 * status says in progress while the run is not on it (a Stop or a crash left it so) keeps its ■ in
 * the accent but does not blink, and says "in progress", not "running". A checklist step the run
 * ended under is ■ "stopped" in faint: it neither finished nor is still to do. A cancelled task is
 * × in faint: settled with a reason, not done.
 */
export type PlanBoxState = 'done' | 'running' | 'in_progress' | 'blocked' | 'stopped' | 'todo' | 'cancelled'

export const PLAN_BOX: Record<PlanBoxState, { glyph: string; label: string; cls: string }> = {
  done: { glyph: '■', label: 'done', cls: 'text-[var(--success)]' },
  running: { glyph: '■', label: 'running', cls: 'text-[var(--accent)] g-blink' },
  in_progress: { glyph: '■', label: 'in progress', cls: 'text-[var(--accent)]' },
  blocked: { glyph: '■', label: 'blocked', cls: 'text-[var(--danger)]' },
  stopped: { glyph: '■', label: 'stopped', cls: 'text-[var(--faint)]' },
  todo: { glyph: '□', label: 'to do', cls: 'text-[var(--faint)]' },
  cancelled: { glyph: '×', label: 'cancelled', cls: 'text-[var(--faint)]' },
}

/**
 * Which box a task gets. `current`: the run's activity names this task (it can be on a task before
 * the tree's status catches up). `running`: a run is going now. Only the CURRENT leaf blinks: after
 * a Stop the tree keeps a task `in_progress` until it is re-run, and a later plain chat turn in the
 * session is "a run going" too — that must not make the stopped task look worked on (final review
 * M8). A milestone (`leaf` false) is never the one running — its tasks are.
 */
export function planBoxState(status: string, a: { current?: boolean; running: boolean; leaf?: boolean }): PlanBoxState {
  if (status === 'done') return 'done'
  if (status === 'cancelled') return 'cancelled'
  if (status === 'blocked') return 'blocked'
  const active = status === 'in_progress' || (!!a.current && a.running)
  if (!active) return 'todo'
  return a.running && a.current && a.leaf !== false ? 'running' : 'in_progress'
}
