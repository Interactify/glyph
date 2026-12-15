import { Fragment, useMemo, useRef, useState } from 'react'
import { changeStarts, diffCounts, diffRows, foldUnchanged, type DiffRow } from '../lib/diffRows'
import { Icon } from './Icon'

export type DiffMode = 'whole' | 'changes'
const MODE_KEY = 'glyph.changes.mode'

export function readMode(): DiffMode {
  try { return localStorage.getItem(MODE_KEY) === 'changes' ? 'changes' : 'whole' } catch { return 'whole' }
}

// The row tint is light enough to read code through; the sign column carries the strong colour, a
// bar down the edge of each change like the one an editor draws in its gutter.
const ROW_LOOK: Record<'ctx' | 'add' | 'del', { bg?: string; edge?: string; sign: string; signColor: string }> = {
  ctx: { sign: ' ', signColor: 'var(--faint)' },
  add: { bg: 'color-mix(in srgb, var(--success) 22%, transparent)', edge: 'var(--success)', sign: '+', signColor: 'var(--success)' },
  del: { bg: 'color-mix(in srgb, var(--danger) 22%, transparent)', edge: 'var(--danger)', sign: '−', signColor: 'var(--danger)' },
}

function Line({ r, i }: { r: DiffRow; i: number }) {
  if (r.kind === 'gap') {
    return (
      <div data-row-kind="gap" className="col-span-4 px-3 py-0.5 text-[11px] text-[var(--faint)] bg-[var(--panel)]">
        {'⋯'} {r.text}
      </div>
    )
  }
  const look = ROW_LOOK[r.kind]
  const style = look.bg ? { background: look.bg } : undefined
  return (
    <>
      <span data-row={i} className="sys select-none text-right pr-2 pl-2 text-[var(--faint)]" style={style}>{r.old ?? ''}</span>
      <span className="sys select-none text-right pr-2 text-[var(--faint)]" style={style}>{r.new ?? ''}</span>
      <span className="select-none pr-2 pl-1.5 text-center font-semibold"
            style={{ ...style, color: look.signColor, boxShadow: look.edge ? `inset 3px 0 0 ${look.edge}` : undefined }}>{look.sign}</span>
      <span data-row-kind={r.kind} className="whitespace-pre pr-4"
            style={{ ...style, color: r.kind === 'ctx' ? 'var(--muted)' : 'var(--text)' }}>{r.text || ' '}</span>
    </>
  )
}

/**
 * One file's change, drawn as an editor draws it: the whole file with line numbers, the added lines
 * green, the removed ones red, in place. "Changes" folds the long unchanged stretches away (each
 * fold opens on a click); ↑ ↓ jump from one change to the next.
 */
export function FileDiff({ diff, mode, onMode }: { diff: string; mode: DiffMode; onMode: (m: DiffMode) => void }) {
  const rows = useMemo(() => diffRows(diff), [diff])
  const counts = useMemo(() => diffCounts(rows), [rows])
  const starts = useMemo(() => changeStarts(rows), [rows])
  const shown = useMemo(() => (mode === 'changes' ? foldUnchanged(rows) : [{ kind: 'rows' as const, from: 0, to: rows.length }]), [rows, mode])
  const [opened, setOpened] = useState<Set<number>>(new Set())
  const box = useRef<HTMLDivElement>(null)
  const at = useRef(-1)

  const jump = (delta: number) => {
    if (!starts.length || !box.current) return
    at.current = (at.current + delta + starts.length) % starts.length
    const target = starts[at.current]
    // A change inside a fold opens that fold first, so there is something to scroll to.
    const fold = shown.find((s) => s.kind === 'fold' && target >= s.from && target < s.to)
    if (fold) setOpened((o) => new Set(o).add(fold.from))
    requestAnimationFrame(() => {
      box.current?.querySelector(`[data-row="${target}"]`)?.scrollIntoView({ block: 'center' })
    })
  }

  return (
    <div className="flex-1 min-h-0 flex flex-col">
      <div className="flex items-center gap-2 px-3 py-1.5 border-b border-[var(--border-soft)] text-[11px]">
        <span className="sys" style={{ color: 'var(--success)' }}>+{counts.added}</span>
        <span className="sys" style={{ color: 'var(--danger)' }}>{'−'}{counts.removed}</span>
        <div role="group" aria-label="How much of the file" className="ml-3 flex border border-[var(--border-soft)]">
          {(['whole', 'changes'] as const).map((m) => (
            <button key={m} type="button" aria-pressed={mode === m} onClick={() => onMode(m)}
                    className={`px-2 py-0.5 ${mode === m ? 'bg-[var(--panel)] text-[var(--text)]' : 'text-[var(--muted)] hover:text-[var(--text)]'}`}>
              {m === 'whole' ? 'Whole file' : 'Changes only'}
            </button>
          ))}
        </div>
        <span className="ml-auto flex items-center gap-1 text-[var(--faint)]">
          {starts.length} {starts.length === 1 ? 'change' : 'changes'}
          <button type="button" aria-label="Previous change" title="Previous change" disabled={!starts.length}
                  className="px-1 hover:text-[var(--text)] disabled:opacity-40" onClick={() => jump(-1)}>{'↑'}</button>
          <button type="button" aria-label="Next change" title="Next change" disabled={!starts.length}
                  className="px-1 hover:text-[var(--text)] disabled:opacity-40" onClick={() => jump(1)}>{'↓'}</button>
        </span>
      </div>
      <div ref={box} className="flex-1 min-h-0 overflow-auto text-[12px] leading-[1.6] bg-[var(--bg)]" data-testid="diff-view">
        <div className="grid min-w-max py-1" style={{ gridTemplateColumns: 'max-content max-content max-content 1fr' }}>
          {shown.map((s) => {
            if (s.kind === 'fold' && !opened.has(s.from)) {
              const n = s.to - s.from
              return (
                <button key={`f${s.from}`} type="button" data-row={s.from}
                        className="col-span-4 flex items-center gap-2 px-3 py-0.5 text-left text-[11px] text-[var(--faint)] bg-[var(--panel)] hover:text-[var(--text)]"
                        onClick={() => setOpened((o) => new Set(o).add(s.from))}>
                  <Icon name="list" size={11} /> {n} unchanged lines
                </button>
              )
            }
            return (
              <Fragment key={`r${s.from}`}>
                {rows.slice(s.from, s.to).map((r, k) => <Line key={s.from + k} r={r} i={s.from + k} />)}
              </Fragment>
            )
          })}
        </div>
      </div>
    </div>
  )
}

export function saveMode(m: DiffMode) {
  try { localStorage.setItem(MODE_KEY, m) } catch { /* a convenience only */ }
}
