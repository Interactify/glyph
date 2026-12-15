import type { ReactNode } from 'react'

// The composer toggle (think / auto-approve / deep-research / depth) and any on-off chip. Square,
// like every control (spec §1.3); it presses through g-press.
export function Pill({
  active = false,
  onClick,
  title,
  className = '',
  disabled = false,
  children,
}: { active?: boolean; onClick?: () => void; title?: string; className?: string; disabled?: boolean; children: ReactNode }) {
  return (
    <button
      type="button"
      onClick={onClick}
      title={title}
      aria-pressed={active}
      disabled={disabled}
      className={`g-press inline-flex items-center gap-1 rounded-md border px-2.5 py-1 text-xs ${
        active
          ? 'border-[var(--border-soft)] bg-[var(--accent-soft)] text-[var(--accent-2)]'
          : 'border-[var(--border-soft)] bg-transparent text-[var(--faint)] hover:text-[var(--muted)]'
      } ${disabled ? 'opacity-50 cursor-not-allowed' : ''} ${className}`}
    >
      {children}
    </button>
  )
}
