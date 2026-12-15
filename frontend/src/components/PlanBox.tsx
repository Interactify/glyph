import type { CSSProperties } from 'react'
import { PLAN_BOX, type PlanBoxState } from '../lib/status'

/** A plan task's square pixel box (lib/status PLAN_BOX), an image with its word for a screen reader. */
export function PlanBox({ state }: { state: PlanBoxState }) {
  const b = PLAN_BOX[state]
  return (
    <span data-plan-box="" role="img" aria-label={b.label} className={`shrink-0 ${b.cls}`}>{b.glyph}</span>
  )
}

/**
 * The plan's progress bar: tasks done of tasks (lib/planProgress — the caller passes its count, this
 * never recounts). The fill moves by transform (`g-fill`, scaleX), never by width.
 */
export function PlanProgressBar({ done, total }: { done: number; total: number }) {
  if (total <= 0) return null
  return (
    <div role="progressbar" aria-label="Plan progress" aria-valuemin={0} aria-valuemax={total} aria-valuenow={done}
         className="h-1.5 bg-[var(--border)] overflow-hidden">
      <span className="g-fill block h-full bg-[var(--success)]"
            style={{ '--g-fill': String(done / total) } as CSSProperties} />
    </div>
  )
}
