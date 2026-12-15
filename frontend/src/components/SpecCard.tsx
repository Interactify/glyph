import { useEffect, useState } from 'react'
import { useScope } from '../store/scope'

export function SpecCard() {
  const spec = useScope((s) => s.spec)
  const confirmed = !!spec?.confirmed
  const [open, setOpen] = useState(!confirmed)

  useEffect(() => {
    if (confirmed) setOpen(false)
  }, [confirmed])

  if (!spec || !spec.active) return null

  const activeItems = (spec.items ?? []).filter((it) => it.status !== 'dropped')
  const openTopics = spec.open_topics ?? []
  const outOfScope = spec.out_of_scope ?? []

  return (
    <div className="shrink-0 mx-4 mt-3 mb-1 overflow-hidden border border-[var(--border)] bg-[var(--panel)]">
      <button
        type="button"
        onClick={() => setOpen((o) => !o)}
        className="g-press w-full flex items-center gap-2 px-3 py-2.5 text-left select-none bg-transparent text-[var(--text)]"
        aria-expanded={open}
      >
        <span aria-hidden="true" className="shrink-0 w-[10px] text-[var(--faint)]">{open ? '▾' : '▸'}</span>
        <span className="eyebrow">Project spec</span>
        <span className="sys text-xs text-[var(--faint)]">
          {activeItems.length} item{activeItems.length === 1 ? '' : 's'}
          {!confirmed && openTopics.length > 0 ? ` · ${openTopics.length} open` : ''}
        </span>
        <div className="flex-1" />
        {confirmed ? (
          <span className="g-done shrink-0 text-[11px] text-[var(--success)]">✓ confirmed</span>
        ) : (
          <span className="shrink-0 text-[11px] text-[var(--accent)]">interviewing</span>
        )}
      </button>

      {open && (
        <div className="border-t border-[var(--border)] px-3 py-2.5 space-y-2.5 text-[12px]">
          {spec.goal && (
            <div>
              <div className="eyebrow text-[10px] text-[var(--faint)]">Goal</div>
              <div className="mt-0.5 text-[var(--text)] leading-relaxed">{spec.goal}</div>
            </div>
          )}

          {(spec.tech_stack || spec.quality_bar || spec.reference || spec.audience) && (
            <div className="grid grid-cols-1 sm:grid-cols-2 gap-2 pt-0.5">
              {spec.tech_stack && (
                <div>
                  <div className="eyebrow text-[10px] text-[var(--faint)]">Tech &amp; platform</div>
                  <div className="mt-0.5 text-[var(--muted)]">{spec.tech_stack}</div>
                </div>
              )}
              {spec.quality_bar && (
                <div>
                  <div className="eyebrow text-[10px] text-[var(--faint)]">Quality bar</div>
                  <div className="mt-0.5 text-[var(--muted)]">{spec.quality_bar}</div>
                </div>
              )}
              {spec.reference && (
                <div>
                  <div className="eyebrow text-[10px] text-[var(--faint)]">Reference target</div>
                  <div className="mt-0.5 text-[var(--muted)]">{spec.reference}</div>
                </div>
              )}
              {spec.audience && (
                <div>
                  <div className="eyebrow text-[10px] text-[var(--faint)]">Audience</div>
                  <div className="mt-0.5 text-[var(--muted)]">{spec.audience}</div>
                </div>
              )}
            </div>
          )}

          {activeItems.length > 0 && (
            <div>
              <div className="eyebrow text-[10px] text-[var(--faint)] mb-1">Agreed scope</div>
              <div className="border border-[var(--border)] divide-y divide-[var(--border)]">
                {activeItems.map((it) => (
                  <div key={it.id} className="g-row flex items-baseline gap-2 px-2.5 py-1.5">
                    <span className="sys shrink-0 text-[10px] text-[var(--accent)]">{it.id}</span>
                    <span className="shrink-0 text-[10px] px-1 border border-[var(--border-soft)] text-[var(--faint)]">
                      {it.area}
                    </span>
                    <span className="flex-1 text-[var(--text)]">{it.text}</span>
                  </div>
                ))}
              </div>
            </div>
          )}

          {outOfScope.length > 0 && (
            <div>
              <div className="eyebrow text-[10px] text-[var(--faint)]">Out of scope</div>
              <div className="mt-0.5 text-[var(--faint)]">{outOfScope.join(' · ')}</div>
            </div>
          )}

          {!confirmed && openTopics.length > 0 && (
            <div>
              <div className="eyebrow text-[10px] text-[var(--faint)]">Still to clarify</div>
              <div className="mt-0.5 text-[var(--muted)]">{openTopics.join(' · ')}</div>
            </div>
          )}
        </div>
      )}
    </div>
  )
}
