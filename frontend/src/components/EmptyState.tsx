import type { ReactNode } from 'react'
import { PixelGlyph } from './ui/PixelGlyph'

// An empty panel, in the Terminal Night voice: a small static pixel glyph, ONE line saying what is
// missing, and at most one action. `hint` is the quieter line under it, for the panels whose empty
// state must say how the list gets filled (a scan, a server, a schedule).
export function EmptyState({
  title,
  hint,
  action,
  className = '',
}: {
  title: string
  hint?: ReactNode
  action?: ReactNode
  className?: string
}) {
  return (
    <div data-empty-state="" className={`flex flex-col items-center justify-center text-center gap-2 py-10 px-6 ${className}`}>
      <PixelGlyph className="mb-1" />
      <div className="text-[13px] text-[var(--text)]">{title}</div>
      {hint && <div className="max-w-sm text-xs text-[var(--faint)]">{hint}</div>}
      {action && <div className="mt-2">{action}</div>}
    </div>
  )
}
