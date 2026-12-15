import { useMemo, useState } from 'react'
import { type ActivityRow as ActivityRowData } from '../store/sessionState'
import { Icon } from './Icon'
import { ActionDetail, fmtMs, type ToolActionData } from './ToolAction'
import { StatusGlyph } from './StatusGlyph'
import { fmtClock } from '../lib/time'
import { STATUS_GLYPH } from '../lib/status'
import { sshHost } from '../lib/sshHost'
import { actionLabel, browserAction, displayToolName, foldedLine } from '../lib/actionView'

export { fmtMs }

/**
 * One step in the activity rail, read the way the conversation's tool row reads (redesign A2): ONE
 * line — the status glyph (✓ done and nothing else, ✗ failed, a blinking ■ under the scan band while
 * it runs, a faint ■ for a step the run ended under), the tool in accent-2, what it was about, how it
 * ended, the duration. When it ran is the line's tooltip and, with the page it ended on, the first
 * thing in the opened view.
 */
export function ActivityRow({ row, sessionId }: { row: ActivityRowData; sessionId?: string | null }) {
  const [open, setOpen] = useState(false)
  const status = (row.status in STATUS_GLYPH ? row.status : 'running') as keyof typeof STATUS_GLYPH
  const mark = STATUS_GLYPH[status]
  const running = status === 'running'
  const res = row.result as { url?: string; new_url?: string } | undefined
  const url = res?.url || res?.new_url
  const action = row.tool === 'browser' ? browserAction(row.args) : undefined
  const host = row.tool === 'shell' ? sshHost(row.args) : null
  const label = useMemo(() => actionLabel(row.tool, row.args, row.summary), [row.tool, row.args, row.summary])
  // Folded the way every action row folds: what it was about, and beside it how it ended — a
  // failure's reason included, which a red glyph alone does not say.
  const { main, ending } = foldedLine(label, row.args)
  // The same view the conversation opens onto — this rail used to dump the raw arguments and
  // JSON.stringify of the result, with a command's output as one escaped string.
  const detail = useMemo<ToolActionData>(() => ({
    id: row.id, tool: row.tool, args: row.args, result: row.result, status: row.status,
    summary: row.summary, ms: row.ms, hasShot: row.hasShot, hasVideo: row.hasVideo,
  }), [row])
  return (
    <div className="g-cv-line text-[11px] min-w-0">
      <div data-activity-line="" title={row.at != null ? fmtClock(row.at) : undefined}
           className={`g-row flex items-center gap-1.5 px-2 py-1 border min-w-0 ${
             running ? 'g-scan border-[var(--border-soft)]' : 'border-[var(--border)]'}`}>
        <button type="button" className="flex-1 flex gap-1.5 items-center text-left min-w-0 hover:text-[var(--text)]"
                aria-expanded={open} onClick={() => setOpen((o) => !o)}>
          <StatusGlyph mark={mark} title={status === 'stopped' ? 'Stopped before it returned' : undefined} />
          <span className="text-[var(--accent-2)] shrink-0" title={row.tool}>{displayToolName(row.tool)}</span>
          {host && (
            <span className="shrink-0 inline-flex items-center gap-0.5 text-[var(--info)]" title={`Ran on ${host}`}>
              <Icon name="globe" size={10} /> {host}
            </span>
          )}
          {action && <span className="text-[var(--accent)] shrink-0">{action}</span>}
          <span className="text-[var(--muted)] truncate flex-1 min-w-0" title={label.what || undefined}>{main}</span>
        </button>
        {/* How it ended keeps a share of the line of its own: the rail is 256px, and squeezed in
            beside the tool and its target it was the first thing cut. Outside the button, so the
            button stays the step's name and the reason stays readable. */}
        {ending && (
          <span className={`shrink-0 max-w-[45%] truncate ${status === 'error' ? 'text-[var(--danger)]' : 'text-[var(--faint)]'}`}
                title={ending}>{ending}</span>
        )}
        {!running && row.ms != null && <span className="sys shrink-0 text-[var(--faint)]">{fmtMs(row.ms)}</span>}
      </div>
      {open && (
        <div className="px-2 pb-2 pt-1">
          {(row.at != null || url) && (
            <div className="sys mb-1 flex gap-2 text-[var(--faint)] min-w-0">
              {row.at != null && <span className="shrink-0">{fmtClock(row.at)}</span>}
              {url && <span className="truncate">{url}</span>}
            </div>
          )}
          <ActionDetail action={detail} sessionId={sessionId} />
        </div>
      )}
    </div>
  )
}
