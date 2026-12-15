import { useState } from 'react'
import { useSessionState, EMPTY_SLICE } from '../store/sessionState'
import { Icon } from './Icon'
import { PlanBox } from './PlanBox'
import type { PlanBoxState } from '../lib/status'

export function PlanCard({ sessionId }: { sessionId: string | null }) {
  // The checklist only — the slice around it changes on every streamed token.
  const steps = useSessionState((s) => ((sessionId ? s.slices[sessionId] : undefined) ?? EMPTY_SLICE).plan)
  const [open, setOpen] = useState(false)
  if (steps.length === 0) return null

  const done = steps.filter((s) => s.status === 'done').length
  const allDone = done === steps.length
  // The run ended while a step still read as running. The agent lays out its steps with the
  // `checklist` tool and is meant to call it again to tick items off; when it does not, the card used
  // to show a play icon on the same step forever — on a session that had finished and delivered its
  // work. Called a checklist on screen too: "Plan" is the task tree, and this is not that.
  const stoppedIdx = steps.findIndex((s) => s.status === 'stopped')
  // The step in focus: the active one, else the first not-yet-done, else the last.
  const currentIdx = (() => {
    const a = steps.findIndex((s) => s.status === 'active')
    if (a !== -1) return a
    const p = steps.findIndex((s) => s.status !== 'done')
    return p !== -1 ? p : steps.length - 1
  })()
  const current = steps[currentIdx]

  return (
    <div className="mb-3 border border-[var(--border)] bg-[var(--panel)] p-3">
      <button className="w-full flex items-center gap-2 text-left" onClick={() => setOpen((v) => !v)}>
        <span className="text-[var(--accent)] shrink-0">
          <Icon name={allDone ? 'check' : stoppedIdx !== -1 ? 'stop' : 'play'} size={13} />
        </span>
        <span className="eyebrow shrink-0">
          {allDone
            ? 'Checklist done'
            : stoppedIdx !== -1
              ? `Stopped at step ${stoppedIdx + 1} of ${steps.length}`
              : `Step ${currentIdx + 1} of ${steps.length}`}
        </span>
        <span className="flex-1 text-sm truncate text-[var(--text)]">
          {allDone ? `${done}/${steps.length} steps done` : current?.text}
        </span>
        <span className="text-xs text-[var(--faint)] shrink-0">{done}/{steps.length} {open ? '▾' : '▸'}</span>
      </button>
      {open && (
        <ul className="space-y-1 mt-2">
          {steps.map((s, i) => {
            // The plan rail's pixel boxes: ■ done, ■ the active step (blinking), □ the rest. A step
            // the run ended under reads ■ "stopped" — neither running nor still to do (final review M7).
            const box: PlanBoxState = s.status === 'done' ? 'done' : s.status === 'active' ? 'running'
              : s.status === 'stopped' ? 'stopped' : 'todo'
            return (
              <li
                key={i}
                className={`flex items-center gap-2 text-sm ${s.status === 'active' ? 'text-[var(--text)]' : 'text-[var(--muted)]'} ${s.status === 'done' ? 'line-through' : ''}`}
              >
                <span className="text-[10px] text-[var(--faint)] w-4 shrink-0 text-right">{i + 1}</span>
                <PlanBox state={box} />
                <span className="flex-1">{s.text}</span>
              </li>
            )
          })}
        </ul>
      )}
    </div>
  )
}
