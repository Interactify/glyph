import { useState, useEffect } from 'react'
import { useScope } from '../store/scope'
import { scopeProgress } from '../lib/scopeProgress'

export function ScopeCard() {
  const dimensions = useScope((s) => s.dimensions)
  const { covered, filled, total } = scopeProgress(dimensions)

  // Default: open while not fully filled; auto-collapse when all done
  const allFilled = total > 0 && filled === total
  const [open, setOpen] = useState(!allFilled)

  // When dimensions arrive and all get filled, collapse automatically
  useEffect(() => {
    if (allFilled) setOpen(false)
  }, [allFilled])

  if (dimensions.length === 0) return null

  const fill = total > 0 ? filled / total : 0
  const barColor = allFilled ? 'var(--success)' : 'var(--accent)'

  return (
    <div
      // shrink-0 is load-bearing: the Plan tab is an overflowing flex column, and clipping
      // our own overflow drops this item's automatic minimum size to 0 — without it the column
      // squeezes the card to a 2px sliver once a plan tree fills the panel. Pinned, the card keeps
      // its height and the column scrolls instead.
      className="shrink-0 mx-4 mt-3 mb-1 overflow-hidden border border-[var(--border)] bg-[var(--panel)]"
    >
      {/* Header — always visible, clickable to toggle */}
      <button
        type="button"
        onClick={() => setOpen((o) => !o)}
        className="g-press w-full flex items-center gap-2 px-3 py-2.5 text-left select-none bg-transparent text-[var(--text)]"
        aria-expanded={open}
      >
        <span aria-hidden="true" className="shrink-0 w-[10px] text-[var(--faint)]">{open ? '▾' : '▸'}</span>

        {/* Title */}
        <span className="eyebrow">Scope</span>

        {/* Count — filled (covered + skipped) so it matches the bar AND the gate (complete when filled===total) */}
        <span className="sys text-xs text-[var(--faint)]" title={`${covered} covered · ${filled - covered} not applicable`}>
          {filled}/{total}
        </span>

        {/* Progress bar — fills remaining space; scaleX in steps (g-fill), never a width */}
        <div
          className="flex-1 ml-1 overflow-hidden bg-[var(--border)]"
          style={{ height: 3 }}
          role="progressbar"
          aria-valuenow={filled}
          aria-valuemax={total}
        >
          <div
            className="g-fill h-full"
            style={{ ['--g-fill' as string]: String(fill), background: barColor }}
          />
        </div>

        {/* Filled count mark */}
        {allFilled && (
          <span aria-label="all filled" role="img" className="g-done shrink-0 text-[11px] text-[var(--success)]">✓</span>
        )}
      </button>

      {/* Body — collapsible */}
      {open && (
        <div className="border-t border-[var(--border)]">
          {dimensions.map((dim) => {
            const isCovered = dim.status === 'covered'
            const isSkipped = dim.status === 'skipped'
            // missing is the default

            return (
              <div
                key={dim.key}
                className="g-row flex items-baseline gap-2 px-3 py-1.5 text-[12px] border-b border-[var(--border)]"
              >
                {/* Status icon */}
                <span
                  className="shrink-0 mt-0.5"
                  style={{
                    color: isCovered
                      ? 'var(--success)'
                      : isSkipped
                      ? 'var(--muted)'
                      : 'var(--faint)',
                  }}
                >
                  <span aria-hidden="true">{isCovered ? '✓' : '·'}</span>
                </span>

                {/* Label */}
                <span
                  className="shrink-0 font-medium"
                  style={{
                    color: isCovered
                      ? 'var(--text)'
                      : isSkipped
                      ? 'var(--muted)'
                      : 'var(--faint)',
                    minWidth: '6rem',
                  }}
                >
                  {dim.label}
                </span>

                {/* Value / annotation */}
                {isCovered && dim.value ? (
                  <span
                    className="flex-1 truncate"
                    style={{ color: 'var(--muted)' }}
                    title={dim.value}
                  >
                    {dim.value}
                  </span>
                ) : isSkipped ? (
                  <span className="flex-1 italic" style={{ color: 'var(--faint)' }}>
                    not applicable
                  </span>
                ) : (
                  <span className="flex-1 italic" style={{ color: 'var(--faint)', opacity: 0.6 }}>
                    missing
                  </span>
                )}
              </div>
            )
          })}
        </div>
      )}
    </div>
  )
}
