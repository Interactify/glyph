import type { ReactNode } from 'react'

export type CardTone = 'default' | 'danger' | 'warn' | 'success' | 'info'

// One card language: tone picks the matching border/bg token pair (semantic colors live in
// index.css). Replaces the per-card inline hex combos (#5a2a1a/#241410, #5a4a1a/#241f10, …).
// Terminal Night (spec §1.3): a card is a 1px rule on a surface step — no shadow, no blur.
const TONE_BORDER: Record<CardTone, string> = {
  default: 'border-[var(--border)]',
  danger: 'border-[var(--danger-border)]',
  warn: 'border-[var(--warn-border)]',
  success: 'border-[var(--success-border)]',
  info: 'border-[var(--info-border)]',
}
const TONE_BG: Record<CardTone, string> = {
  default: 'bg-[var(--panel)]',
  danger: 'bg-[var(--danger-bg)]',
  warn: 'bg-[var(--warn-bg)]',
  success: 'bg-[var(--success-bg)]',
  info: 'bg-[var(--info-bg)]',
}
export const CARD_TONES = Object.fromEntries(
  (Object.keys(TONE_BORDER) as CardTone[]).map((t) => [t, `${TONE_BORDER[t]} ${TONE_BG[t]}`]),
) as Record<CardTone, string>

/** The default card's classes, for an element that cannot be a <Card> (a <li>, a <details>). */
export const CARD = `rounded-lg border ${CARD_TONES.default}`

/**
 * `selected` swaps the tone's border for the accent one. It is a prop, not a caller's appended
 * `border-[var(--accent)]`: two utilities for one property are emitted in Tailwind's order, not the
 * class string's, so whichever one wins is an accident (the Parts card needed `!` to win).
 */
export function Card({
  tone = 'default',
  selected = false,
  className = '',
  children,
}: { tone?: CardTone; selected?: boolean; className?: string; children: ReactNode }) {
  const border = selected ? 'border-[var(--accent)]' : TONE_BORDER[tone]
  return (
    <div data-card="" data-selected={selected || undefined}
         className={`rounded-lg border ${border} ${TONE_BG[tone]} ${className}`}>
      {children}
    </div>
  )
}
