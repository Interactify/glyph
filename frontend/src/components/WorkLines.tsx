import { useState, type ReactNode } from 'react'
import type { Message } from '../store/sessionState'
import type { Burst, WorkFold } from '../lib/workFold'
import { fmtDuration } from '../lib/time'
import { toolIcon } from '../lib/toolIcon'
import { parseCompletedFileWrite } from '../lib/streamFileWrite'
import { Icon } from './Icon'
import { wasOpened } from './ToolAction'

// The two folded lines of the conversation (lib/workFold): a run of tool calls, and the whole work
// of a chunk an answer closed. Each is one quiet line in the machine voice that opens to the rows it
// stands for, rendered by the conversation's own renderer — a line only replaces rows, it never
// redraws them its own way.

type RenderRow = (m: Message) => ReactNode

function Line({ open, onToggle, icon, children }: {
  open: boolean; onToggle: () => void; icon: ReturnType<typeof toolIcon>; children: ReactNode
}) {
  return (
    <button type="button" aria-expanded={open} onClick={onToggle}
            className="sys flex items-center gap-1.5 min-w-0 max-w-full text-left text-[12px] text-[var(--faint)] hover:text-[var(--text)]">
      <span aria-hidden="true" className="shrink-0">{open ? '▾' : '▸'}</span>
      <Icon name={icon} size={12} className="shrink-0" />
      <span className="truncate min-w-0">{children}</span>
    </button>
  )
}

const Failed = ({ n }: { n: number }) =>
  n > 0 ? <span className="text-[var(--danger)]"> · {n} failed</span> : null

export function BurstLine({ b, renderRow, keepFileWrites = false }: {
  b: Burst; renderRow: RenderRow
  /** In an active (unanswered) turn, keep finished file writes/edits visible as 1-line receipts
   *  under the burst header so a file that just finished streaming does not vanish into the fold. */
  keepFileWrites?: boolean
}) {
  // Open from the start when it holds a step the person has open: a lone step they were reading
  // becomes a burst the moment the next one starts, and must not fold away under them.
  const [open, setOpen] = useState(() => b.rows.some((m) => wasOpened(m.refId, m.at)))
  const shown = b.rows.filter(
    (m) => m.status === 'running'
      || wasOpened(m.refId, m.at)
      || (keepFileWrites && parseCompletedFileWrite(m.tool || '', m.args) !== null),
  )
  const named = b.counts.map(([t, n]) => `${t} ${n}`).join(' · ')
  const ms = b.ms != null ? ` · ${fmtDuration(b.ms)}` : ''
  return (
    <div data-burst="" className="max-w-[760px] min-w-0">
      <Line open={open} onToggle={() => setOpen(!open)} icon={toolIcon(b.counts[0]?.[0])}>
        {b.rows.length} steps · {named}{ms}<Failed n={b.failed} />
      </Line>
      {open ? (
        <div className="mt-1 space-y-1">{b.rows.map((m) => <div key={m.id}>{renderRow(m)}</div>)}</div>
      ) : shown.length > 0 ? (
        // What it is doing now stays in view: a closed burst must not hide a step that is running —
        // nor one the person opened, which stays where it is when it returns.
        <div className="mt-1 space-y-1">{shown.map((m) => <div key={m.id}>{renderRow(m)}</div>)}</div>
      ) : null}
    </div>
  )
}

export function WorkLine({ w, renderRow }: { w: WorkFold; renderRow: RenderRow }) {
  const [open, setOpen] = useState(false)
  const parts = [
    // "Took", not "Worked": the time runs from what began the chunk (your message, or the answer
    // before) to the answer — what you waited, which can include a queue or a busy model server.
    w.ms != null ? `Took ${fmtDuration(w.ms)}` : 'Work',
    `${w.steps} ${w.steps === 1 ? 'step' : 'steps'}`,
    ...(w.notes ? [`${w.notes} ${w.notes === 1 ? 'note' : 'notes'}`] : []),
  ]
  return (
    <div data-work="" className="max-w-[760px] min-w-0">
      <Line open={open} onToggle={() => setOpen(!open)} icon="activity">
        {parts.join(' · ')}<Failed n={w.failed} />
      </Line>
      {open && (
        <div className="mt-1.5 pl-3 border-l border-[var(--border)] space-y-1.5">
          {w.items.map((x) => 'kind' in x && x.kind === 'burst'
            ? <BurstLine key={x.key} b={x} renderRow={renderRow} />
            : <div key={(x as Message).id}>{renderRow(x as Message)}</div>)}
        </div>
      )}
    </div>
  )
}
